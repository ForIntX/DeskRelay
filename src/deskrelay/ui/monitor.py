from pathlib import Path
from time import monotonic

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QSplitter,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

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
from ..services.discovery import SOURCE_NAMES
from ..services.media import MediaWatch
from ..services.native_media import BackgroundWatch, NativePlayer
from ..services.progress import duration, media_progress
from .action_review import ACTIONS, ActionPicker, Review, description, test_mode_notice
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
        layout.addWidget(self.sources.tabs)
        self.panes = QSplitter()
        self.panes.setChildrenCollapsible(False)
        self.panes.setHandleWidth(12)
        layout.addWidget(self.panes, 1)
        self.editor.setMinimumWidth(325)
        self.panes.addWidget(self.editor)
        editor.addWidget(self.sources, 1)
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
        self.preview.setChecked(True)
        row(box, self.preview, None, label("Gecikme"), self.delay)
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
        item.setText(f"{display}\n{tr(SOURCE_NAMES[kind])}{suffix}")

    def update_action(self):
        if not self.action.group.checkedButton():
            return
        key = self.action.key
        preview = self.preview.isChecked()
        if self.timer and self.dry_run:
            self.summary.setText(test_mode_notice(self.selected_action))
        else:
            self.summary.setText(description(key, preview, self.delay.value()))
        if self.queue_hidden:
            self.start.setText(tr("Listeyi kontrol et"))
        else:
            self.start.setText(
                tr("Kontrol et ve başlat" if not preview and key != "notify" else "İzlemeyi başlat")
            )

    def review(self, confirm=False):
        dialog = Review(self, confirm)
        result = dialog.exec()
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

    def update_queue(self):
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
        self.progress.setText(tr("Tüm işler bittiğinde geri sayım başlar."))

    def remove(self):
        i = self.items.currentRow()
        if i >= 0:
            self.queue.pop(i)
            self.items.takeItem(i)
            if self.queue:
                self.items.setCurrentRow(min(i, len(self.queue) - 1))
            self.update_queue()

    def controls(self):
        for w in (self.editor, self.action, self.delay, self.preview, self.start):
            w.setEnabled(self.timer is None)
        self.bar.setVisible(self.timer is not None)
        self.update_queue()
        self.stop.setEnabled(self.timer is not None)
        self.later.setVisible(self.timer is not None)
        self.stop.setVisible(self.timer is not None)
        self.start.setVisible(self.timer is None)
        self.later.setEnabled(bool(self.timer and self.timer.deadline is not None))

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
        if not self.dry_run and self.selected_action != "notify" and not self.review(confirm=True):
            return
        self.title = " + ".join(title for _, title, _ in self.queue)[:120]
        self.warned = False
        try:
            self.db.save(delay=self.delay.value(), monitoring=self.title)
            # Validate existing jobs before launching commands, preserving display order.
            ordered = sorted(enumerate(self.queue), key=lambda pair: pair[1][0] == "command")
            self.indices = [i for i, _ in ordered]
            self.started = monotonic()
            for _, (kind, _, data) in ordered:
                if kind == "process":
                    self.jobs.append(ExistingProcess(*data))
                elif kind == "codex":
                    self.jobs.append(CodexTurn(Path(data[0]), data[1]))
                elif kind == "media":
                    watcher = BackgroundWatch if isinstance(data[0], NativePlayer) else MediaWatch
                    self.jobs.append(watcher(*data))
                elif kind == "command":
                    self.jobs.append(JobCommand(*data))
                else:
                    raise ValueError(tr("Tablodan izlenebilir bir iş seç."))
            log.info(
                "monitor started kinds=%s action=%s test=%s",
                [row[0] for row in self.queue],
                self.selected_action,
                self.dry_run,
            )
            self.timer = CompletionTimer(self.jobs, delay=self.delay.value())
            self.controls()
            if self.dry_run:
                self.window.alert(test_mode_notice(self.selected_action))
            self.pulse.start(200 if any(k == "media" for k, _, _ in self.queue) else 750)
            self.tick()
        except Exception as error:
            self.fail(error)

    def tick(self):
        if not self.timer:
            return
        try:
            left = self.timer.remaining()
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

    def render_progress(self, left):
        mode = tr("Deneme" if self.dry_run else ACTIONS[self.selected_action])
        done = sum(v is not None for v in self.timer.progress)
        percent = 100 * done // len(self.jobs)
        self.bar.setValue(percent)
        for index, job, result in zip(self.indices, self.jobs, self.timer.progress):
            kind, title, data = self.queue[index]
            state = tr("Tamamlandı" if result is not None else "Çalışıyor")
            if kind == "media" and result is None:
                watch = job.watch if isinstance(job, BackgroundWatch) else job
                if watch:
                    state = (
                        tr("Medya oturumu bekleniyor.")
                        if watch.windows and watch.windows.lost_at is not None
                        else media_progress(watch.previous) or state
                    )
            suffix = f" · PID {data[0]}" if kind == "process" else ""
            item = self.items.item(index)
            display = (
                item.toolTip()
                if kind == "command"
                else job_title(title)
                if kind == "process"
                else title
            )
            item.setText(f"{state}     /     {display}{suffix}")
        if left is None:
            elapsed = duration(monotonic() - self.started)
            message = (
                mode
                + "   ·   "
                + tr(
                    "{done}/{total} iş tamamlandı (%{percent})   ·   İzleme {elapsed}",
                    done=done,
                    total=len(self.jobs),
                    percent=percent,
                    elapsed=elapsed,
                )
            )
        else:
            message = (
                mode + "   ·   " + tr("{time} kaldı", time=f"{left // 60:02d}:{left % 60:02d}")
            )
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
                self.db.save(monitoring=None)
            except Exception as error:
                failure("monitor cancel persistence", error)
                self.progress.setText(tr("İzleme iptal edildi. Durum kaydedilemedi."))

    def fail(self, error):
        failure("monitor stopped", error)
        message = tr("İzleme durdu · ") + str(error)
        self.reset(message)
        try:
            self.db.record(self.title, "İşlem başarısız")
        except Exception as exc:
            failure("monitor history", exc)
            self.progress.setText(message + tr(" · Geçmiş kaydedilemedi."))
        self.window.alert(message.splitlines()[0])

    def reset(self, message):
        self.pulse.stop()
        self.timer = None
        for job in self.jobs:
            if getattr(job, "tree", None) is not None:
                job.tree.close()
            if isinstance(job, JobCommand):
                job.output.close()
        self.jobs.clear()
        self.queue.clear()
        self.items.clear()
        self.controls()
        self.progress.setText(message)
        self.window.status.setText(tr("İzleme kapalı"))
        self.window.update_tray()
