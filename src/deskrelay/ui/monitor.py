import sqlite3
import sys
from pathlib import Path
from time import monotonic, time

from PySide6.QtCore import QProcess, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QSplitter,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from ..core import memory
from ..core.jobs import (
    MAX_DELAY_MINUTES,
    CodexTurn,
    CompletionTimer,
    ExistingProcess,
    JobCommand,
)
from ..diagnostics import failure, log
from ..i18n import job_title, tr
from ..services.actions import finish
from ..services.browser import BrowserPlayer, BrowserWatch
from ..services.chain import ChainStep
from ..services.cycles import Goal
from ..services.discovery import SOURCE_NAMES
from ..services.native_media import BackgroundWatch
from ..services.progress import duration, media_progress
from ..services.restart import Handoff, command, validate_request
from ..services.youtube import LinkPlayer, video_id
from .action_review import ACTIONS, ActionPicker, Review, description, test_mode_notice
from .chain import ChainDialog, display
from .restart import Continuation, Proposal
from .sources import Sources
from .widgets import DelaySpinBox, bind, button, card, label, row


class JobRowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        # QListView stretches each row to the viewport. Avoid caching a wider
        # minimum from the text or the layout before the scrollbar appears.
        size.setWidth(1)
        return size


class Monitor(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.queue = []
        self.chain = None
        self.end_dialog = None
        self.timer = None
        self.jobs = []
        self.pulse = QTimer(self)
        self.pulse.timeout.connect(self.tick)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        title = label("İş bitince kapat", "title")
        self.progress = label("Tüm işler bittiğinde geri sayım başlar.", "accent")
        self.progress.setWordWrap(True)
        header = row(layout, title, self.progress)
        header.setSpacing(24)
        header.setStretch(1, 1)
        self.show_queue = button("", self.restore_queue, "showQueue")
        header.addWidget(self.show_queue)
        self.bar = QProgressBar()
        bind(self.bar, "Tamamlanan işlerin oranı", "accessibleName")
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        layout.addWidget(self.bar)
        self.editor = QWidget()
        editor = QVBoxLayout(self.editor)
        editor.setContentsMargins(0, 0, 0, 0)
        editor.setSpacing(11)
        self.sources = Sources(self.editor)
        self.link_player = None
        self.link_button = button("Bağlantıyla aç", self.open_link, "viewControl")
        self.link_button.hide()
        self.chain_button = button("Görev zinciri…", self.configure_chain, "viewControl")
        self.chain_button.hide()
        row(layout, self.sources.tabs, None, self.link_button, self.chain_button)
        self.panes = QSplitter()
        self.panes.setChildrenCollapsible(False)
        self.panes.setHandleWidth(12)
        layout.addWidget(self.panes, 1)
        self.editor.setMinimumWidth(325)
        self.panes.addWidget(self.editor)
        editor.addWidget(self.sources, 1)
        self.mode_note = label("")
        self.mode_note.setWordWrap(True)
        editor.addWidget(self.mode_note)
        self.sources.table.itemSelectionChanged.connect(self.media_options)
        form = card(editor)
        self.command_panel = form.parentWidget()
        form.addWidget(label("Çalıştırılacak komut", "accent"))
        self.cmd = QLineEdit()
        bind(self.cmd, "Çalıştırılacak komut", "accessibleName")
        bind(
            self.cmd,
            "Komut ve bağımsız değişkenler · boşluklu yolları çift tırnağa al",
            "placeholderText",
        )
        form.addWidget(self.cmd)
        form.addWidget(label("Çalışma klasörü", "accent"))
        self.directory = QLineEdit(str(Path.home()))
        bind(self.directory, "Çalışma klasörü", "accessibleName")
        self.browse = button("Klasör seç", self.choose)
        row(form, self.directory, self.browse)
        self.sources.tabs.currentChanged.connect(self.update_queue)
        self.sources.table.itemDoubleClicked.connect(lambda item, col: self.add())
        self.add_button = button("Listeye ekle", self.add)
        self.space_index = editor.count()
        editor.addStretch(0)
        row(editor, None, self.add_button)
        self.queue_panel = QWidget()
        self.queue_panel.setMinimumWidth(264)
        self.panes.addWidget(self.queue_panel)
        self.panes.setSizes([470, 345])
        queue_layout = QVBoxLayout(self.queue_panel)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        queue_layout.setSpacing(10)
        self.queue_title = label("", "section")
        self.remove_button = button("Kaldır", self.remove)
        self.inspect = button("Ayrıntıları gör", self.review)
        self.switch_view = button("Büyüt", self.update_queue, "viewControl")
        self.toggle_queue = button("Gizle", self.hide_queue, "viewControl")
        bind(self.toggle_queue, "Listeyi gizle", "accessibleName")
        bind(self.toggle_queue, "Listeyi gizle", "toolTip")
        self.queue_hidden = False
        self.switch_view.setCheckable(True)
        panel_header = row(
            queue_layout, self.queue_title, None, self.switch_view, self.toggle_queue
        )
        panel_header.setSpacing(6)
        self.items = QListWidget()
        self.items.setObjectName("queue")
        self.items.setAlternatingRowColors(True)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.items.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.items.setItemDelegate(JobRowDelegate(self.items))
        self.items.setUniformItemSizes(True)
        bind(self.items, "İzlenen işler", "accessibleName")
        self.items.currentRowChanged.connect(lambda i: self.remove_button.setEnabled(i >= 0))
        queue_layout.addWidget(self.items, 1)
        row(queue_layout, None, self.inspect, self.remove_button)
        box = card(layout)
        self.action = ActionPicker()
        box.addWidget(self.action)
        self.delay = DelaySpinBox()
        self.delay.setRange(0, MAX_DELAY_MINUTES * 60 + 59)
        bind(self.delay, " sn", "suffix")
        self.delay.setValue(self.db.get("delay", 120))
        self.preview = bind(QCheckBox(), "Deneme modu")
        self.preview.setChecked(self.db.get("test_mode", True))
        self.wait_for_task = False
        self.delegate_index = None
        self.copied_key = None
        self.resume_task = None
        self.continuation = self.handoff = self.proposal = None
        self.after = button("Açılışta çalıştır…", self.configure_restart, "viewControl")
        row(box, self.preview, self.after, None, label("Gecikme"), self.delay)
        self.summary = label("", "accent")
        self.summary.setWordWrap(True)
        self.start = button("İzlemeyi başlat", self.arm, "primary")
        self.stop = button("İptal et", self.cancel)
        self.later = button("5 dk ertele", self.postpone)
        row(layout, self.summary, self.later, self.stop, self.start).setStretch(0, 1)
        self.action.group.buttonToggled.connect(self.update_action)
        self.preview.toggled.connect(self.update_action)
        self.delay.valueChanged.connect(self.update_action)
        self.update_action()
        self.controls()

    def translate(self):
        self.sources.translate()
        self.update_queue()
        if self.timer:
            self.render_progress(self.last_remaining)
        else:
            for i in range(len(self.queue)):
                self.render_job(i)

    def render_job(self, index):
        kind, title, data = self.queue[index]
        item = self.items.item(index)
        display = (
            item.toolTip()
            if kind == "command"
            else job_title(title)
            if kind == "process"
            else title
        )
        suffix = f"   ·   PID {data[0]}" if kind == "process" else ""
        if kind == "media":
            suffix = " · " + data[2].label()
            item.setToolTip(title + suffix)
        item.setText(f"{display}\n{tr(SOURCE_NAMES[kind])}{suffix}")

    @property
    def full_access(self):
        switch = self.window.options.get("full_access")
        return bool(switch and switch.isChecked())

    def clear_run_key(self):
        if self.copied_key:
            clipboard = QApplication.clipboard()
            if clipboard.text() == self.copied_key:
                clipboard.clear()
            self.copied_key = None
        if self.handoff:
            self.handoff.run_key = None

    def configure_restart(self):
        if self.timer:
            gate = self.handoff
            if not gate or not gate.run_key or self.delegate_index is not None:
                return
            answer = QMessageBox.question(
                self,
                "DeskRelay",
                tr(
                    "Anahtarı yalnızca güvendiğin yerel aracın DESKRELAY_RUN_KEY ortam değişkenine aktar. Sohbete yazma. Pano geçmişinde kalabilir. Kopyalansın mı?"
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer == QMessageBox.Yes and self.handoff is gate and gate.run_key:
                self.copied_key = gate.run_key
                QApplication.clipboard().setText(gate.run_key)
            return
        dialog = Continuation(self)
        if dialog.exec() == QDialog.Accepted:
            self.continuation = dialog.task
            self.wait_for_task = dialog.wait
            self.update_action()
        dialog.deleteLater()

    def update_action(self):
        if not self.action.group.checkedButton():
            return
        key = self.action.key
        preview = self.preview.isChecked()
        self.after.setVisible(key == "restart" and not self.chain)
        if key != "restart":
            self.wait_for_task = False
            self.continuation = None
        manual = bool(self.handoff and self.handoff.run_key and self.delegate_index is None)
        self.after.setEnabled(self.timer is None or manual)
        self.after.setText(
            tr(
                "Anahtarı kopyala"
                if manual
                else "Komut seçildi"
                if self.continuation
                else "Tam erişim · Komut bekle"
                if self.wait_for_task and self.full_access and not preview
                else "Komut bekle"
                if self.wait_for_task
                else "Açılışta çalıştır…"
            )
        )
        if self.timer and self.dry_run:
            self.summary.setText(test_mode_notice(self.selected_action))
        else:
            self.summary.setText(description(key, preview, self.delay.value()))
        if self.queue_hidden:
            self.start.setText(tr("Listeyi kontrol et"))
        elif sum(kind == "command" for kind, _, _ in self.queue) > 1:
            self.start.setText(
                tr(
                    "Paralel çalıştır"
                    if preview or key == "notify"
                    else "Paralel çalıştırmayı incele"
                )
            )
        else:
            self.start.setText(
                tr("Kontrol et ve başlat" if not preview and key != "notify" else "İzlemeyi başlat")
            )

    def review(self, confirm=False):
        try:
            dialog = Review(self, confirm)
        except (OSError, RuntimeError, ValueError, TypeError, sqlite3.Error) as error:
            failure("review checkpoint", error)
            self.progress.setText(tr("AI kayıtları okunamadı."))
            return False
        result = dialog.exec()
        if confirm and result == QDialog.Accepted and dialog.delegate is not None:
            self.delegate_index = dialog.delegate.currentData()
        if result == QDialog.Accepted and dialog.resume_option and dialog.resume_option.isChecked():
            self.resume_task = dialog.resume
        dialog.deleteLater()
        return result == QDialog.Accepted

    def choose(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr("Çalışma klasörü"), self.directory.text()
        )
        if folder:
            self.directory.setText(folder)

    def hide_queue(self):
        self.switch_view.setChecked(False)
        self.queue_hidden = True
        self.update_queue()
        self.show_queue.setFocus()

    def restore_queue(self):
        self.queue_hidden = False
        self.update_queue()
        self.items.setFocus()

    def open_link(self):
        if self.link_player and not self.link_player.channel.closed:
            QMessageBox.information(
                self, "DeskRelay", tr("Önce açık DeskRelay video sekmesini kapat.")
            )
            return
        link, ok = QInputDialog.getText(
            self,
            tr("YouTube bağlantısı aç"),
            tr("Tek video varsayılan tarayıcıda açılır. YouTube bağlantısını yapıştır."),
        )
        if not ok:
            return
        try:
            track = video_id(link)
        except ValueError:
            QMessageBox.warning(self, "DeskRelay", tr("Geçerli bir YouTube video bağlantısı gir."))
            return
        try:
            player = LinkPlayer(track)
            player.start()
            self.link_player = player
            if not QDesktopServices.openUrl(QUrl(player.url)):
                player.close()
                raise OSError("open")
        except OSError as error:
            failure("YouTube link", error)
            QMessageBox.warning(self, "DeskRelay", tr("Tarayıcı bağlantısı açılamadı."))
            return
        self.progress.setText(
            tr("Videoyu başlat ve DeskRelay’de Medya bölümünden YouTube · DeskRelay satırını seç.")
        )

    def media_options(self):
        active = self.sources.kind == "media"
        self.link_button.setVisible(active and sys.platform in ("win32", "linux"))
        self.link_button.setEnabled(self.timer is None)
        self.mode_note.setVisible(active)
        if not active:
            return
        if not self.sources.selected() and sys.platform in ("win32", "linux"):
            text = "Videoyu tarayıcıda oynat. Desteklenen oturumlar burada otomatik görünür."
        else:
            text = "Seçilen video bitince eylem uygulanır. Bitiş doğrulanamazsa onayın gerekebilir."
        self.mode_note.setText(tr(text))

    def update_queue(self):
        self.media_options()
        size = len(self.queue)
        if not size or self.timer:
            self.switch_view.setChecked(False)
            self.queue_hidden = False
        self.update_action()
        self.show_queue.setVisible(self.queue_hidden)
        self.show_queue.setText(tr("Listeyi göster ({count})", count=size))
        expanded = self.switch_view.isChecked()
        selecting = not expanded and self.timer is None
        command = self.sources.kind == "command"
        self.editor.setVisible(selecting)
        self.sources.tabs.setVisible(selecting)
        self.sources.setVisible(not command)
        self.command_panel.setVisible(command)
        self.chain_button.setVisible(command and selecting)
        self.editor.layout().setStretch(self.space_index, int(command))
        self.queue_panel.setVisible(bool(size) and not self.queue_hidden)
        self.queue_title.setText(tr("İş listem  ·  {count}", count=size))
        self.switch_view.setText(tr("Yan yana" if expanded else "Büyüt"))
        for widget in (self.inspect, self.remove_button, self.switch_view, self.toggle_queue):
            widget.setVisible(self.timer is None)

    def add(self):
        kind = self.sources.kind
        if kind == "command":
            args = QProcess.splitCommand(self.cmd.text())
            directory = Path(self.directory.text()).expanduser()
            if not args or not directory.is_dir():
                self.progress.setText(tr("Komutu ve çalışma klasörünü kontrol et."))
                return
            selected = [(kind, Path(args[0]).name, (args, directory), self.cmd.text())]
        else:
            selected = [
                (entry.source, entry.name, entry.args, entry.tooltip or entry.name)
                for entry in self.sources.selected()
            ]
            if not selected:
                self.progress.setText(tr("Tablodan izlenebilir bir iş seç."))
                return
        before = len(self.queue)
        for kind, title, data, tip in selected:
            if kind == "media" and any(
                k == kind and d[0].owner == data[0].owner and d[1].track == data[1].track
                for k, _, d in self.queue
            ):
                continue
            # A terminal job can acquire a label after it has already been queued.
            if kind == "process" and any(k == kind and d == data for k, _, d in self.queue):
                continue
            if (kind, title, data) in self.queue:
                continue
            if kind == "media":
                data = (*data, Goal())
            self.queue.append((kind, title, data))
            self.items.addItem("")
            self.items.item(self.items.count() - 1).setToolTip(tip)
            self.render_job(len(self.queue) - 1)
        self.update_queue()
        if len(self.queue) > before:
            self.items.setCurrentRow(len(self.queue) - 1)
            QTimer.singleShot(0, self.items.scrollToBottom)
        if kind == "command" and self.editor.isVisible():
            self.cmd.setFocus()
            self.cmd.selectAll()
        if len(self.queue) > 1 and all(k == "command" for k, _, _ in self.queue):
            self.progress.setText(tr("Sırayla çalıştırmak için Görev zinciri’ni aç."))
        else:
            self.progress.setText(tr("Tüm işler bittiğinde geri sayım başlar."))

    def add_context(self, record):
        if self.timer:
            return
        key = record["id"]
        entry = ("context", f"DeskRelay · #{key}", (key, memory.fingerprint(record)))
        if entry not in self.queue:
            self.queue.append(entry)
            self.items.addItem("")
            self.items.item(len(self.queue) - 1).setToolTip(entry[1])
        if self.queue_hidden:
            self.restore_queue()
        index = self.queue.index(entry)
        self.render_job(index)
        self.items.setCurrentRow(index)
        self.update_queue()
        self.progress.setText(tr("AI kaydı doğrulanamazsa bitiş eylemi iptal edilir."))

    def remove(self):
        i = self.items.currentRow()
        if i >= 0:
            self.queue.pop(i)
            self.items.takeItem(i)
            if self.queue:
                self.items.setCurrentRow(min(i, len(self.queue) - 1))
            self.update_queue()

    def controls(self):
        for key in ("test_mode", "full_access"):
            if key in self.window.options:
                self.window.options[key].setEnabled(self.timer is None)
        for w in (self.editor, self.action, self.after, self.delay, self.preview, self.start):
            w.setEnabled(self.timer is None)
        self.bar.setVisible(self.timer is not None)
        self.update_queue()
        self.stop.setEnabled(self.timer is not None)
        self.later.setVisible(self.timer is not None)
        self.stop.setVisible(self.timer is not None)
        self.start.setVisible(self.timer is None)
        self.later.setEnabled(bool(self.timer and self.timer.deadline is not None))

    def configure_chain(self):
        if self.timer:
            return
        if self.queue_hidden:
            self.restore_queue()
        if any(kind != "command" for kind, _, _ in self.queue):
            self.progress.setText(tr("Zincir için yalnızca komutları listeye ekle."))
            return
        if len(self.queue) < 2:
            self.progress.setText(tr("Listeye en az iki komut ekle, sonra Görev zinciri’ni aç."))
            return
        if self.wait_for_task or self.continuation:
            self.progress.setText(
                tr("Önce açılış komutunu kaldır. Zincir kendi adımlarıyla devam eder.")
            )
            return
        tasks = []
        for _, _, (args, directory) in self.queue:
            try:
                tasks.append(command(args, directory))
            except (ValueError, OSError, RuntimeError):
                self.items.setCurrentRow(len(tasks))
                self.progress.setText(tr("Komutu ve çalışma klasörünü kontrol et."))
                return
        dialog = ChainDialog(self, tasks)
        if dialog.exec() == QDialog.Accepted:
            self.start_chain(dialog.plan, dialog.preview)
        dialog.deleteLater()

    def resume_chain(self, plan):
        if self.timer or self.queue or not plan.offset:
            raise ValueError(tr("Görev zinciri geçersiz."))
        self.start_chain(plan, False)

    def start_chain(self, plan, preview):
        """Only called after explicit chain review or a claimed login continuation."""
        if self.timer:
            raise RuntimeError(tr("Görev zinciri geçersiz."))
        self.chain = plan
        self.previous_mode = self.preview.isChecked(), self.delay.value(), self.action.key
        self.selected_action = plan.action
        self.dry_run = preview
        self.title = f"{plan.offset + 1}–{plan.total} · DeskRelay"
        self.warned = False
        try:
            self.db.save(monitoring=self.title, restart_once=None)
            self.preview.setChecked(preview)
            self.delay.setValue(plan.delay)
            self.select_action(plan.action)
            self.queue.clear()
            self.items.clear()
            self.queue_hidden = False
            self.indices = []
            previous = None
            for i, task in enumerate(plan.steps):
                data = (task["argv"], Path(task["cwd"]))
                self.queue.append(("command", Path(task["argv"][0]).name, data))
                self.items.addItem("")
                self.items.item(i).setToolTip(f"{i + 1 + plan.offset}.  {display(task)}")
                if plan.split and i >= plan.split:
                    continue
                previous = ChainStep(task, plan.offset + i + 1, plan.total, previous, self.db)
                self.jobs.append(previous)
                self.indices.append(i)
            self.started = monotonic()
            self.last_wall = time()
            log.info(
                "chain started steps=%d offset=%d split=%d test=%s",
                plan.total,
                plan.offset,
                plan.split,
                preview,
            )
            self.begin_polling(self.jobs)
        except Exception as error:
            self.fail(error)

    def select_action(self, key):
        for option in self.action.group.buttons():
            if option.objectName() == key:
                option.setChecked(True)
                return

    def begin_polling(self, tracked):
        self.last_remaining = None
        self.timer = CompletionTimer(tracked, delay=self.delay.value())
        self.controls()
        if self.dry_run and self.window.options["test_notice"].isChecked():
            if self.window.isVisible() and not self.window.isMinimized():
                self.window.notice.present(self.selected_action)
            self.window.alert(test_mode_notice(self.selected_action))
        self.pulse.start(200 if any(k == "media" for k, _, _ in self.queue) else 750)
        self.tick()

    def arm(self):
        if self.timer:
            return
        if not self.queue:
            self.add()
        if not self.queue:
            return
        if self.queue_hidden:
            self.restore_queue()
            self.progress.setText(tr("Başlatmadan önce iş listesini kontrol et."))
            return
        self.selected_action = self.action.key
        self.dry_run = self.preview.isChecked()
        real_resume = (
            self.selected_action == "restart"
            and not self.dry_run
            and (self.wait_for_task or self.continuation)
        )
        self.delegate_index = None
        self.resume_task = None
        if not self.dry_run and self.selected_action != "notify" and not self.review(confirm=True):
            return
        if (real_resume or self.resume_task) and not self.window.desktop.enabled():
            self.resume_task = None
            self.progress.setText(tr("Önce Ayarlar’dan oturum açıldığında başlatmayı etkinleştir."))
            return
        self.title = " + ".join(title for _, title, _ in self.queue)[:120]
        self.warned = False
        try:
            if self.resume_task:
                validate_request(self.db, self.resume_task)
            self.db.save(delay=self.delay.value(), monitoring=self.title, restart_once=None)
            if real_resume and self.wait_for_task:
                self.handoff = Handoff(self.db, full_access=self.full_access)
                log.info("waiting for sign-in command full_access=%s", self.full_access)
            # Validate existing jobs before launching commands, preserving display order.
            ordered = sorted(enumerate(self.queue), key=lambda pair: pair[1][0] == "command")
            self.indices = [i for i, _ in ordered]
            self.started = monotonic()
            self.last_wall = time()
            for index, (kind, _, data) in ordered:
                if kind == "context":
                    check = memory.ContextCheck(self.db, *data)
                    check.poll()
                    self.jobs.append(check)
                elif kind == "process":
                    self.jobs.append(ExistingProcess(*data))
                elif kind == "codex":
                    self.jobs.append(CodexTurn(Path(data[0]), data[1]))
                elif kind == "media":
                    if isinstance(data[0], BrowserPlayer):
                        self.jobs.append(BrowserWatch(*data))
                    else:
                        self.jobs.append(BackgroundWatch(*data[:2]))
                elif kind == "command":
                    if self.handoff and self.delegate_index == index:
                        self.jobs.append(JobCommand(*data, run_key=self.handoff.run_key))
                    else:
                        self.jobs.append(JobCommand(*data))
                else:
                    raise ValueError(tr("Tablodan izlenebilir bir iş seç."))
            log.info(
                "monitor started kinds=%s action=%s test=%s",
                [row[0] for row in self.queue],
                self.selected_action,
                self.dry_run,
            )
            tracked = self.jobs + [self.handoff] if self.handoff else self.jobs
            self.begin_polling(tracked)
        except Exception as error:
            self.fail(error)

    def tick(self):
        if not self.timer:
            return
        try:
            now = time()
            # Monotonic clocks may exclude system sleep. Never dispatch from
            # an expired deadline or stale worker result after a long gap.
            if (
                not self.dry_run
                and self.selected_action != "notify"
                and abs(now - self.last_wall) > 12
            ):
                raise RuntimeError(tr("İzleme kesintiye uğradı. Güç eylemi iptal edildi."))
            self.last_wall = now
            left = self.timer.remaining()
            if self.handoff and self.handoff.run_key is None and self.copied_key:
                self.clear_run_key()
            if self.handoff and self.handoff.task and not self.continuation:
                self.continuation = self.handoff.task
                self.update_action()
            if left is None and self.end_dialog is None and self.proposal is None:
                if self.handoff and self.handoff.proposal:
                    self.ask_command()
                    return
                for index, job in zip(self.indices, self.jobs):
                    if isinstance(job, BackgroundWatch) and job.needs_confirmation:
                        self.ask_video_end(job, self.queue[index][1])
                        break
            self.later.setEnabled(left is not None)
            if left is None or left > 0:
                self.last_remaining = left
                self.render_progress(left)
                if left is None:
                    self.warned = False
                elif left <= 30 and not self.warned:
                    self.warned = True
                    self.window.alert(self.progress.text())
            else:
                self.pulse.stop()
                self.timer = None  # disarm before potentially reentrant OS calls
                log.info("countdown expired")
                result = finish(
                    self.db,
                    self.window.desktop,
                    self.title,
                    self.selected_action,
                    self.dry_run,
                    self.chain.continuation()
                    if self.chain
                    else self.resume_task or self.continuation,
                )
                self.reset(tr(result))
                self.window.alert(
                    tr(result)
                    + " · "
                    + " + ".join(job_title(part) for part in self.title.split(" + "))
                )
                return
        except Exception as error:
            self.fail(error)

    def ask_command(self):
        self.update_action()
        gate = self.handoff
        box = Proposal(self.window, gate.proposal)
        self.proposal = box

        def answered(result):
            box.deleteLater()
            if self.proposal is not box:
                return
            self.proposal = None
            if result == QDialog.Accepted:
                gate.task = gate.proposal
                gate.proposal = None
            else:
                self.cancel()

        box.finished.connect(answered)
        self.window.reveal()
        box.open()

    def ask_video_end(self, job, title):
        question = tr("Oynatıcı bitişi doğrulamadı. Seçtiğin video sonuna kadar oynadı mı?")
        box = QMessageBox(QMessageBox.Question, "DeskRelay", question, parent=self.window)
        box.setTextFormat(Qt.PlainText)
        details = (
            title + "\n\n" + description(self.selected_action, self.dry_run, self.delay.value())
        )
        if job.watch.browser and job.watch.browser.unregistered:
            details += "\n\n" + tr(
                "Tarayıcı erişilebilirlik servisine bağlı değil. Sekmelerini kaydedip tarayıcıyı tamamen kapat ve yeniden aç."
            )
        box.setInformativeText(details)
        yes = box.addButton(tr("Video bitti, devam et"), QMessageBox.AcceptRole)
        no = box.addButton(tr("İzlemeyi iptal et"), QMessageBox.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        self.end_dialog = box

        def answered(_):
            box.deleteLater()
            if self.end_dialog is not box:
                return
            self.end_dialog = None
            if box.clickedButton() is yes:
                job.confirm_end()
            else:
                self.cancel()

        box.finished.connect(answered)
        self.window.alert(question)
        box.open()

    def render_progress(self, left):
        mode = tr("Deneme" if self.dry_run else ACTIONS[self.selected_action])
        done = sum(v is not None for v in self.timer.progress[: len(self.jobs)])
        total = len(self.jobs)
        if self.chain:
            mode = tr("Görev zinciri") + " · " + mode
            done += self.chain.offset
            total = self.chain.total
            if self.chain.split:
                for i in range(self.chain.split, len(self.queue)):
                    item = self.items.item(i)
                    phase = tr("Atlanacak" if self.dry_run else "Oturum açınca")
                    item.setText(f"{phase}     /     {item.toolTip()}")
        percent = 100 * done // total
        self.bar.setValue(percent)
        for index, job, result in zip(self.indices, self.jobs, self.timer.progress):
            kind, title, data = self.queue[index]
            state = tr("Tamamlandı" if result is not None else "Çalışıyor")
            if isinstance(job, ChainStep) and not job.done:
                if job.command is None:
                    state = tr("Sırada")
                else:
                    self.items.setCurrentRow(index)
            if kind == "media" and result is None:
                watch = job.watch if isinstance(job, BackgroundWatch) else job
                if isinstance(watch, BrowserWatch):
                    state = watch.progress()
                elif job.needs_confirmation:
                    state = tr("Bitiş için onay bekleniyor.")
                elif watch:
                    state = (
                        tr("Medya oturumu bekleniyor.")
                        if watch.timeline and watch.timeline.lost_at is not None
                        else tr(
                            "Edge bitişi doğrulamadı · YouTube için Bağlantıyla aç seçeneğini kullan."
                        )
                        if watch.timeline
                        and watch.timeline.edge
                        and watch.previous.position >= watch.previous.duration
                        else tr("Sarma sonrası oynatma bekleniyor.")
                        if watch.timeline
                        and watch.timeline.seeking
                        and watch.previous.status == "Playing"
                        else media_progress(watch.previous) or state
                    )
            if kind == "context" and result is not None:
                state = tr("AI kaydı doğrulandı")
            suffix = f" · PID {data[0]}" if kind == "process" else ""
            item = self.items.item(index)
            display = (
                item.toolTip()
                if kind == "command"
                else job_title(title)
                if kind == "process"
                else title
            )
            if kind == "media":
                state = data[2].label() + " · " + state
                item.setToolTip(state + " · " + display)
            item.setText(f"{state}     /     {display}{suffix}")
        if left is None:
            elapsed = duration(monotonic() - self.started)
            message = (
                mode
                + "   ·   "
                + tr(
                    "{done}/{total} iş tamamlandı (%{percent})   ·   İzleme {elapsed}",
                    done=done,
                    total=total,
                    percent=percent,
                    elapsed=elapsed,
                )
            )
        else:
            message = (
                mode + "   ·   " + tr("{time} kaldı", time=f"{left // 60:02d}:{left % 60:02d}")
            )
        if self.handoff and not self.handoff.task:
            message += " · " + tr("Açılış komutu bekleniyor")
        self.window.status.setText(message)
        self.window.update_tray()
        self.progress.setText(message)

    def postpone(self):
        if self.timer:
            self.timer.postpone()
            self.warned = False
            self.tick()

    def cancel(self):
        if self.timer:
            log.info("monitor canceled")
            self.reset(tr("İzleme iptal edildi. Başlatılan komutlar çalışmaya devam eder."))
            try:
                self.db.save(monitoring=None, restart_inbox=None)
            except Exception as error:
                failure("monitor cancel persistence", error)
                self.progress.setText(tr("İzleme iptal edildi. Durum kaydedilemedi."))

    def fail(self, error):
        failure("monitor stopped", error)
        message = tr("İzleme durdu · ") + str(error)
        notify = self.chain is None or self.chain.notify_failure
        if self.chain:
            failed = next((job for job in self.jobs if not job.done), None)
            if failed:
                self.title = failed.title
                message = (
                    tr("Zincir durdu · {step}", step=failed.title)
                    + " · "
                    + str(error).split("\n")[0]
                )
        self.reset(message)
        try:
            self.db.record(self.title, "İşlem başarısız")
        except Exception as exc:
            failure("monitor history", exc)
            self.progress.setText(message + tr(" · Geçmiş kaydedilemedi."))
        if notify:
            self.window.alert(message.splitlines()[0])

    def reset(self, message):
        self.clear_run_key()
        self.delegate_index = None
        self.wait_for_task = False
        self.window.options["full_access"].setChecked(False)
        self.resume_task = self.continuation = self.handoff = None
        if self.proposal is not None:
            box, self.proposal = self.proposal, None
            box.reject()
        if self.end_dialog is not None:
            box, self.end_dialog = self.end_dialog, None
            box.reject()
        if any(kind == "media" for kind, _, _ in self.queue):
            # Do not re-arm a stale snapshot while the next discovery is pending.
            self.sources.generation += 1
            self.sources.display([], force=True)
        self.window.notice.close()
        self.pulse.stop()
        self.timer = None
        for job in self.jobs:
            if getattr(job, "tree", None) is not None:
                job.tree.close()
            if isinstance(job, BackgroundWatch):
                job.cancel()
            if isinstance(job, JobCommand):
                job.output.close()
            if isinstance(job, ChainStep):
                job.close()
        self.jobs.clear()
        if self.chain:
            preview, delay, action = self.previous_mode
            self.chain = None
            self.preview.setChecked(preview)
            self.delay.setValue(delay)
            self.select_action(action)
        self.queue.clear()
        self.items.clear()
        self.controls()
        self.progress.setText(message)
        self.window.status.setText(tr("İzleme kapalı"))
        self.window.update_tray()
