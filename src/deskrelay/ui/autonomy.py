"""Autonomy settings, background execution status, agent grants, pending runs and notifications."""

from __future__ import annotations

import json
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import memory
from ..core.autonomy import (
    MODE_DESCRIPTIONS,
    MODE_LABELS,
    ExecutionMode,
    format_command_parts,
)
from ..core.credentials import CredentialError
from ..i18n import tr
from ..platforms.background import background_manager
from ..services import permissions
from ..services.lifecycle import STATE_LABELS, ContinuationManager, RunState
from ..services.notifications import (
    NotificationEvent,
    NotificationService,
    build_execution_report,
)
from ..services.workflows import WorkflowEngine
from .preferences import Switch
from .widgets import ComboBox, bind, button, card, label, row


class _NewGrantDialog(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.store = store
        self.created_token = None
        self.setWindowTitle(tr("Yeni AI izni"))
        self.resize(580, 440)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.agent = QLineEdit()
        self.agent.setPlaceholderText("Codex / Claude Code / Gemini CLI / Custom")
        form.addRow(label("AI aracı"), self.agent)
        self.level = ComboBox()
        for lvl, text in permissions.LEVEL_LABELS.items():
            self.level.addItem(tr(text), lvl.value)
        form.addRow(label("İzin seviyesi"), self.level)
        self.project = QLineEdit()
        proj_row = QVBoxLayout()
        row(proj_row, self.project, button("Klasör seç", self._browse))
        form.addRow(label("Proje klasörü"), proj_row)
        self.execs = QLineEdit()
        self.execs.setPlaceholderText(tr("İsteğe bağlı · virgülle ayrılmış çalıştırılabilirler"))
        form.addRow(label("İzinli programlar"), self.execs)
        self.max_exec = QSpinBox()
        self.max_exec.setRange(1, 500)
        self.max_exec.setValue(10)
        form.addRow(label("En fazla çalıştırma"), self.max_exec)
        self.max_rst = QSpinBox()
        self.max_rst.setRange(0, 10)
        self.max_rst.setValue(1)
        form.addRow(label("En fazla yeniden başlatma"), self.max_rst)
        self.allow_restart = QCheckBox(tr("Yeniden başlatma izni ver"))
        self.allow_shutdown = QCheckBox(tr("Kapatma izni ver"))
        form.addRow(label("Güç eylemleri"), self.allow_restart)
        form.addRow(label(""), self.allow_shutdown)
        self.one_time = QCheckBox(tr("Tek seferlik izin"))
        form.addRow(label(""), self.one_time)
        self.error = label("", "warning")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        row(layout, button("Geri dön", self.reject), None, button("İzin oluştur", self._create, "primary"))

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Proje klasörü"))
        if folder:
            self.project.setText(folder)

    def _create(self):
        agent = self.agent.text().strip()
        proj = self.project.text().strip()
        if not agent or not proj:
            self.error.setText(tr("AI aracı ve proje klasörü gerekli."))
            return
        execs = [x.strip() for x in self.execs.text().split(",") if x.strip()]
        power = []
        if self.allow_restart.isChecked():
            power.append("restart")
        if self.allow_shutdown.isChecked():
            power.append("shutdown")
        try:
            grant, token = permissions.create_grant(
                self.store,
                agent_name=agent,
                permission_level=self.level.currentData(),
                project_paths=[proj],
                allowed_executables=execs,
                one_time=self.one_time.isChecked(),
                max_executions=self.max_exec.value(),
                max_restarts=self.max_rst.value(),
                allow_power_actions=power,
            )
            self.created_token = (grant, token)
            self.accept()
        except (ValueError, OSError) as error:
            self.error.setText(str(error))


class _NotificationConfigDialog(QDialog):
    def __init__(self, parent, notifier: NotificationService):
        super().__init__(parent)
        self.notifier = notifier
        self.setWindowTitle(tr("Harici bildirim ayarları"))
        self.resize(560, 400)
        layout = QVBoxLayout(self)
        ok, reason = notifier.credentials.available()
        status = label(reason, "accent" if ok else "warning")
        status.setWordWrap(True)
        layout.addWidget(status)
        cfg = notifier.prefs()
        form = QFormLayout()
        layout.addLayout(form)
        self.tg_on = QCheckBox(tr("Telegram bildirimleri"))
        self.tg_on.setChecked(cfg["telegram_enabled"])
        self.tg_chat = QLineEdit(cfg.get("telegram_chat_id", ""))
        self.tg_token = QLineEdit()
        self.tg_token.setEchoMode(QLineEdit.Password)
        self.tg_token.setPlaceholderText(tr("OS anahtarlığında saklanır (boş bırakılırsa korunur)"))
        form.addRow(self.tg_on, self.tg_chat)
        form.addRow(label("Telegram Bot Token"), self.tg_token)

        self.dc_on = QCheckBox(tr("Discord bildirimleri"))
        self.dc_on.setChecked(cfg["discord_enabled"])
        self.dc_url = QLineEdit()
        self.dc_url.setEchoMode(QLineEdit.Password)
        self.dc_url.setPlaceholderText(tr("Discord Webhook URL (OS anahtarlığında saklanır)"))
        form.addRow(self.dc_on, self.dc_url)

        self.wh_on = QCheckBox(tr("Uzak durum webhook’u"))
        self.wh_on.setChecked(cfg["webhook_enabled"])
        self.wh_url = QLineEdit(cfg.get("webhook_url", ""))
        self.wh_url.setPlaceholderText("https://...")
        self.wh_token = QLineEdit()
        self.wh_token.setEchoMode(QLineEdit.Password)
        self.wh_token.setPlaceholderText(tr("Bearer token (OS anahtarlığında saklanır)"))
        form.addRow(self.wh_on, self.wh_url)
        form.addRow(label("Webhook Token"), self.wh_token)

        self.err = label("", "warning")
        self.err.setWordWrap(True)
        layout.addWidget(self.err)
        row(layout, button("Geri dön", self.reject), None, button("Kaydet", self._save, "primary"))

    def _save(self):
        try:
            self.notifier.save_prefs(
                {
                    "telegram_enabled": self.tg_on.isChecked(),
                    "telegram_chat_id": self.tg_chat.text().strip(),
                    "discord_enabled": self.dc_on.isChecked(),
                    "webhook_enabled": self.wh_on.isChecked(),
                    "webhook_url": self.wh_url.text().strip(),
                }
            )
            if self.tg_token.text().strip():
                self.notifier.set_secret("telegram_bot_token", self.tg_token.text().strip())
            if self.dc_url.text().strip():
                self.notifier.set_secret("discord_webhook_url", self.dc_url.text().strip())
            if self.wh_token.text().strip():
                self.notifier.set_secret("remote_webhook_token", self.wh_token.text().strip())
            self.accept()
        except (CredentialError, ValueError) as error:
            self.err.setText(str(error))


class AutonomyPage(QWidget):
    """Dedicated 5th sidebar page for autonomous execution, permissions, background runner and reports."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.bg = background_manager()
        self.notifier = NotificationService(self.db, local_callback=lambda t, m: window.alert(m))
        self.manager = ContinuationManager(self.db, notifier=self.notifier)
        self.workflows = WorkflowEngine(self.db, self.manager, notifier=self.notifier)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        outer.addWidget(scroll)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 12)
        layout.setSpacing(12)
        scroll.setWidget(content)

        # Header + emergency controls
        header = row(layout, label("Otonomi", "title"), None)
        self.emergency_btn = button("Acil durdur", self.emergency_stop, "warning")
        self.revoke_all_btn = button("Tüm AI izinlerini kaldır", self.revoke_all)
        header.addWidget(self.revoke_all_btn)
        header.addWidget(self.emergency_btn)

        # Master & Mode Card
        mode_card = card(layout)
        mode_card.addWidget(label("Yürütme modu ve güvenlik sınırları", "accent"))
        self.enabled_switch = Switch("Otonom yürütmeyi etkinleştir")
        self.enabled_switch.clicked.connect(self._toggle_enabled)
        mode_card.addWidget(self.enabled_switch)

        self.mode_box = ComboBox()
        for mode in ExecutionMode:
            self.mode_box.addItem(tr(MODE_LABELS[mode]), mode.value)
        self.mode_box.currentIndexChanged.connect(self._change_mode)
        row(mode_card, label("Yürütme modu"), None, self.mode_box)

        self.mode_desc = label("")
        self.mode_desc.setWordWrap(True)
        mode_card.addWidget(self.mode_desc)

        self.max_restarts = QSpinBox()
        self.max_restarts.setRange(0, 10)
        self.max_restarts.valueChanged.connect(
            lambda v: self.window.save_preference("autonomy_max_restarts", v)
        )
        self.max_retries = QSpinBox()
        self.max_retries.setRange(0, 5)
        self.max_retries.valueChanged.connect(
            lambda v: self.window.save_preference("autonomy_max_retries", v)
        )
        self.timeout_min = QSpinBox()
        self.timeout_min.setRange(1, 1440)
        bind(self.timeout_min, " dk", "suffix")
        self.timeout_min.valueChanged.connect(
            lambda v: self.window.save_preference("autonomy_default_timeout", v * 60)
        )
        row(
            mode_card,
            label("En fazla yeniden başlatma"),
            self.max_restarts,
            None,
            label("Deneme sınırı"),
            self.max_retries,
            None,
            label("Zaman aşımı"),
            self.timeout_min,
        )

        # Background Execution Card
        bg_card = card(layout)
        bg_card.addWidget(label("Arka plan çalıştırıcısı ve başlangıç durumu", "accent"))
        self.bg_status_label = label("")
        self.bg_status_label.setWordWrap(True)
        bg_card.addWidget(self.bg_status_label)
        self.enroll_btn = button("Arka plan çalıştırıcısını kur", self._install_runner)
        self.remove_runner_btn = button("Çalıştırıcıyı kaldır", self._remove_runner)
        self.linger_btn = button("Oturum öncesi çalıştırmayı aç", self._enable_pre_login)
        row(bg_card, self.enroll_btn, self.remove_runner_btn, self.linger_btn, None)

        # Pending Continuations & Active Runs Card
        runs_card = card(layout)
        row(runs_card, label("Bekleyen devam istekleri ve çalışmalar", "accent"), None, button("Yenile", self.refresh))
        self.runs_tree = QTreeWidget()
        self.runs_tree.setRootIsDecorated(False)
        self.runs_tree.setMinimumHeight(140)
        self.runs_tree.setHeaderLabels([tr("ID"), tr("AI aracı"), tr("Oturum"), tr("Durum"), tr("Mod")])
        self.runs_tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.runs_tree.header().setStretchLastSection(True)
        self.runs_tree.currentItemChanged.connect(self._show_selected_run)
        runs_card.addWidget(self.runs_tree)
        self.run_detail = QPlainTextEdit()
        self.run_detail.setReadOnly(True)
        self.run_detail.setMaximumHeight(110)
        runs_card.addWidget(self.run_detail)
        row(
            runs_card,
            button("Onayla", self._approve_run, "primary"),
            button("Reddet / İptal et", self._cancel_run),
            button("Raporu gör", self._show_report),
            None,
        )

        # Trusted Agents & Permissions Card
        grants_card = card(layout)
        row(
            grants_card,
            label("Güvenilir AI araçları ve izinler", "accent"),
            None,
            button("Yeni AI izni…", self._new_grant),
            button("Seçili izni kaldır", self._revoke_grant),
        )
        self.grants_tree = QTreeWidget()
        self.grants_tree.setRootIsDecorated(False)
        self.grants_tree.setMinimumHeight(115)
        self.grants_tree.setHeaderLabels([tr("ID"), tr("AI aracı"), tr("İzin seviyesi"), tr("Kullanım"), tr("Durum")])
        self.grants_tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.grants_tree.header().setStretchLastSection(True)
        grants_card.addWidget(self.grants_tree)

        # Notifications Card
        notif_card = card(layout)
        row(
            notif_card,
            label("Bildirim tercihleri", "accent"),
            None,
            button("Telegram / Discord / Webhook…", self._config_notifications),
            button("Deneme bildirimi", self._test_notification),
        )
        self.local_notif = Switch("Yerel masaüstü bildirimleri")
        self.local_notif.clicked.connect(
            lambda checked: self.notifier.save_prefs({"local_enabled": checked})
        )
        notif_card.addWidget(self.local_notif)

        layout.addStretch()
        self.refresh()

    def translate(self):
        self.runs_tree.setHeaderLabels([tr("ID"), tr("AI aracı"), tr("Oturum"), tr("Durum"), tr("Mod")])
        self.grants_tree.setHeaderLabels([tr("ID"), tr("AI aracı"), tr("İzin seviyesi"), tr("Kullanım"), tr("Durum")])
        self.mode_box.blockSignals(True)
        cur = self.mode_box.currentData()
        self.mode_box.clear()
        for mode in ExecutionMode:
            self.mode_box.addItem(tr(MODE_LABELS[mode]), mode.value)
        idx = self.mode_box.findData(cur)
        if idx >= 0:
            self.mode_box.setCurrentIndex(idx)
        self.mode_box.blockSignals(False)
        self.refresh()

    def refresh(self):
        self.enabled_switch.setChecked(bool(self.db.get("autonomy_enabled", False)))
        current_mode = self.db.get("autonomy_mode", ExecutionMode.MANUAL.value)
        self.mode_box.blockSignals(True)
        idx = self.mode_box.findData(current_mode)
        self.mode_box.setCurrentIndex(max(idx, 0))
        self.mode_box.blockSignals(False)
        mode_enum = ExecutionMode(self.mode_box.currentData() or ExecutionMode.MANUAL.value)
        self.mode_desc.setText(tr(MODE_DESCRIPTIONS[mode_enum]))

        self.max_restarts.blockSignals(True)
        self.max_restarts.setValue(int(self.db.get("autonomy_max_restarts", 2)))
        self.max_restarts.blockSignals(False)
        self.max_retries.blockSignals(True)
        self.max_retries.setValue(int(self.db.get("autonomy_max_retries", 2)))
        self.max_retries.blockSignals(False)
        self.timeout_min.blockSignals(True)
        self.timeout_min.setValue(max(1, int(self.db.get("autonomy_default_timeout", 3600)) // 60))
        self.timeout_min.blockSignals(False)

        # Background status
        st = self.bg.status(self.window.desktop)
        lines = [
            f"{tr('Sistem')}: {st.os_name}  ·  {tr('Oturum')}: {st.session_type}",
            f"{tr('Masaüstü')}: {tr('Hazır' if st.desktop_available else 'Yok')}  ·  "
            f"{tr('Oturum açılışında başlat')}: {tr('Açık' if st.autostart_enabled else 'Kapalı')}",
            f"{tr('Arka plan çalıştırıcısı')}: {tr('Kurulu' if st.runner_installed else 'Kurulu değil')}  ·  "
            f"{tr('Oturum öncesi')}: {tr('Açık' if st.pre_login_enabled else 'Kapalı')}",
        ]
        if self.db.get("autonomy_emergency_stop", False):
            lines.insert(0, tr("ACİL DURDURMA ETKİN — Tüm otonom işlemler duraklatıldı."))
        if st.reasons:
            lines.append("\n" + "\n".join(st.reasons))
        self.bg_status_label.setText("\n".join(lines))
        self.linger_btn.setVisible(sys.platform != "darwin")

        # Runs
        self.runs_tree.clear()
        for run in self.manager.list_runs(limit=50):
            prop = memory.get_proposal(self.db, run["proposal_id"]) if run["proposal_id"] else {}
            st_enum = RunState(run["state"])
            item = QTreeWidgetItem(
                self.runs_tree,
                [
                    str(run["id"]),
                    prop.get("agent_name", "-"),
                    prop.get("session_id", "-"),
                    tr(STATE_LABELS.get(st_enum, run["state"])),
                    tr(MODE_LABELS.get(ExecutionMode(run["execution_mode"]), run["execution_mode"])),
                ],
            )
            item.setData(0, Qt.UserRole, run["id"])

        # Grants
        self.grants_tree.clear()
        for g in permissions.list_grants(self.db):
            status_text = (
                tr("İptal edildi")
                if g.is_revoked
                else tr("Süresi doldu")
                if g.is_expired
                else tr("Etkin")
                if g.is_active
                else tr("Sınır doldu")
            )
            item = QTreeWidgetItem(
                self.grants_tree,
                [
                    str(g.id),
                    g.agent_name,
                    tr(permissions.LEVEL_LABELS[g.permission_level]),
                    f"{g.executions_used}/{g.max_executions}",
                    status_text,
                ],
            )
            item.setData(0, Qt.UserRole, g.id)

        self.local_notif.setChecked(bool(self.notifier.prefs().get("local_enabled", True)))

    def _toggle_enabled(self, checked):
        if checked:
            self.window.save_preference("autonomy_emergency_stop", False)
        self.window.save_preference("autonomy_enabled", checked)
        self.refresh()

    def _change_mode(self):
        code = self.mode_box.currentData()
        if code:
            self.window.save_preference("autonomy_mode", code)
            self.refresh()

    def _install_runner(self):
        ok, msg = self.bg.install_runner(pre_login=False)
        QMessageBox.information(self, "DeskRelay", msg) if ok else QMessageBox.warning(self, "DeskRelay", msg)
        self.refresh()

    def _remove_runner(self):
        ok, msg = self.bg.uninstall_runner()
        QMessageBox.information(self, "DeskRelay", msg) if ok else QMessageBox.warning(self, "DeskRelay", msg)
        self.refresh()

    def _enable_pre_login(self):
        answer = QMessageBox.question(
            self,
            "DeskRelay",
            tr("Oturum öncesi arka plan çalıştırmayı etkinleştirmek istiyor musun? Yönetici izni gerekebilir."),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        ok, msg = self.bg.enable_pre_login()
        QMessageBox.information(self, "DeskRelay", msg) if ok else QMessageBox.warning(self, "DeskRelay", msg)
        self.refresh()

    def _selected_run_id(self):
        item = self.runs_tree.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def _show_selected_run(self):
        rid = self._selected_run_id()
        if rid is None:
            self.run_detail.clear()
            return
        run = self.manager.get_run(rid)
        if not run:
            self.run_detail.clear()
            return
        prop = memory.get_proposal(self.db, run["proposal_id"]) if run["proposal_id"] else {}
        parts = format_command_parts(prop) if prop else {}
        text = "\n".join(
            [
                f"{tr('AI aracı')}: {parts.get('agent_name', '-')}   ·   {tr('Oturum referansı')}: {parts.get('session_id', '-')}",
                f"{tr('Program')}: {parts.get('executable', '-')}",
                f"{tr('Argümanlar')}: {parts.get('arguments_display', '-')}",
                f"{tr('Çalışma klasörü')}: {parts.get('working_dir', '-')}",
                f"{tr('Durum')}: {run['state']} ({run['state_reason']})",
            ]
        )
        self.run_detail.setPlainText(text)

    def _approve_run(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        try:
            self.manager.approve_run(rid, actor="user")
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

    def _cancel_run(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        try:
            self.manager.cancel_run(rid, actor="user")
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

    def _show_report(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        try:
            report = build_execution_report(self.db, run_id=rid)
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Çalıştırma raporu"))
        dlg.resize(620, 420)
        lay = QVBoxLayout(dlg)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(json.dumps(report, ensure_ascii=False, indent=2))
        lay.addWidget(view)
        row(lay, None, button("Kapat", dlg.accept))
        dlg.exec()
        dlg.deleteLater()

    def _new_grant(self):
        dlg = _NewGrantDialog(self, self.db)
        if dlg.exec() == QDialog.Accepted and dlg.created_token:
            grant, token = dlg.created_token
            QApplication.clipboard().setText(token)
            QMessageBox.information(
                self,
                "DeskRelay",
                tr(
                    "İzin oluşturuldu (#{id}). Erişim anahtarı bir kez gösterilir ve panoya kopyalandı. Güvenli bir ortam değişkenine (DESKRELAY_AGENT_TOKEN) ekle.",
                    id=grant.id,
                )
                + f"\n\n{token}",
            )
            self.refresh()
        dlg.deleteLater()

    def _revoke_grant(self):
        item = self.grants_tree.currentItem()
        if not item:
            return
        gid = item.data(0, Qt.UserRole)
        permissions.revoke_grant(self.db, gid, actor="user")
        self.refresh()

    def revoke_all(self):
        answer = QMessageBox.question(
            self,
            "DeskRelay",
            tr("Tüm AI izinleri hemen kaldırılsın ve bekleyen devam istekleri iptal edilsin mi?"),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            permissions.revoke_all_grants(self.db, actor="user")
            self.refresh()

    def emergency_stop(self):
        cancelled = self.manager.emergency_stop(actor="user")
        self.window.monitor.cancel()
        QMessageBox.warning(
            self,
            "DeskRelay",
            tr("Acil durdurma etkinleştirildi. İptal edilen işlem: {count}", count=cancelled),
        )
        self.refresh()

    def _config_notifications(self):
        dlg = _NotificationConfigDialog(self, self.notifier)
        dlg.exec()
        dlg.deleteLater()
        self.refresh()

    def _test_notification(self):
        self.notifier.notify(
            NotificationEvent.TASK_COMPLETED,
            "DeskRelay",
            tr("Deneme bildirimi başarıyla gönderildi."),
        )
