"""Autonomy settings, quick-start demo, background status, pending runs, workflows, grants and notifications."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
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
    format_command_line,
    format_command_parts,
    validate_spec,
)
from ..core.credentials import CredentialError
from ..core.store import stamp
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

EVENT_LABELS = {
    NotificationEvent.WORKFLOW_STARTED: "İş akışı başladı",
    NotificationEvent.CONTINUATION_REGISTERED: "Devam komutu kaydedildi",
    NotificationEvent.RESTART_REQUESTED: "Yeniden başlatma istendi",
    NotificationEvent.SHUTDOWN_REQUESTED: "Kapatma istendi",
    NotificationEvent.SESSION_RESUMED: "AI oturumu devam etti",
    NotificationEvent.AUTH_REQUIRED: "Kimlik doğrulama gerekli",
    NotificationEvent.TASK_COMPLETED: "Görev tamamlandı",
    NotificationEvent.TASK_FAILED: "Görev başarısız",
    NotificationEvent.WORKFLOW_COMPLETED: "İş akışı tamamlandı",
    NotificationEvent.INTERVENTION_REQUIRED: "Kullanıcı müdahalesi gerekli",
}

WORKFLOW_STATUS_LABELS = {
    "pending": "Bekliyor",
    "running": "Çalışıyor",
    "paused": "Duraklatıldı",
    "waiting_for_boot": "Açılış bekleniyor",
    "completed": "Tamamlandı",
    "failed": "Başarısız",
    "cancelled": "İptal edildi",
    "expired": "Süresi doldu",
}


class _ModifyProposalDialog(QDialog):
    """Edit a pending continuation command; saving invalidates any previous approval."""

    def __init__(self, parent, proposal: dict):
        super().__init__(parent)
        self.proposal = proposal
        self.validated_spec = None
        self.setWindowTitle(tr("Devam komutunu düzenle"))
        self.resize(620, 400)
        layout = QVBoxLayout(self)
        warning = label(
            "Komut değiştirildiğinde önceki onay iptal edilir ve yeni bir onay isteği oluşturulur.",
            "warning",
        )
        warning.setWordWrap(True)
        layout.addWidget(warning)
        form = QFormLayout()
        layout.addLayout(form)
        self.cmd_edit = QLineEdit(format_command_line(proposal.get("argv") or []))
        form.addRow(label("Komut"), self.cmd_edit)
        self.cwd_edit = QLineEdit(proposal.get("working_dir") or proposal.get("project_path") or "")
        cwd_lay = QVBoxLayout()
        row(cwd_lay, self.cwd_edit, button("Klasör seç", self._browse))
        form.addRow(label("Çalışma klasörü"), cwd_lay)
        self.prompt_edit = QPlainTextEdit(proposal.get("prompt") or "")
        self.prompt_edit.setMaximumHeight(85)
        form.addRow(label("Devam istemi"), self.prompt_edit)
        self.desktop_chk = QCheckBox(tr("Etkileşimli masaüstü gerektirir"))
        self.desktop_chk.setChecked(bool(proposal.get("requires_desktop", False)))
        self.network_chk = QCheckBox(tr("Ağ bağlantısı gerektirir"))
        self.network_chk.setChecked(bool(proposal.get("requires_network", False)))
        form.addRow(label("Gereksinimler"), self.desktop_chk)
        form.addRow(label(""), self.network_chk)
        self.error = label("", "warning")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        row(
            layout,
            button("Geri dön", self.reject),
            None,
            button("Değişiklikleri kaydet", self._save, "primary"),
        )

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Çalışma klasörü"), self.cwd_edit.text())
        if folder:
            self.cwd_edit.setText(folder)

    def _save(self):
        argv = QProcess.splitCommand(self.cmd_edit.text())
        if not argv:
            self.error.setText(tr("Geçerli bir komut gir."))
            return
        try:
            self.validated_spec = validate_spec(
                {
                    "agent_name": self.proposal["agent_name"],
                    "session_id": self.proposal["session_id"],
                    "argv": argv,
                    "project_dir": self.proposal["project_path"],
                    "working_dir": self.cwd_edit.text().strip(),
                    "continuation_prompt": self.prompt_edit.toPlainText(),
                    "required_env": self.proposal.get("required_env") or [],
                    "required_files": self.proposal.get("required_files") or [],
                    "requires_desktop": self.desktop_chk.isChecked(),
                    "requires_network": self.network_chk.isChecked(),
                    "auth_check_argv": self.proposal.get("auth_check_argv"),
                    "expected_completion": self.proposal.get("expected_completion") or "",
                    "progress_summary": self.proposal.get("progress_summary") or "",
                    "remaining_tasks": self.proposal.get("remaining_tasks") or [],
                    "timeout_sec": self.proposal.get("timeout_sec", 3600),
                }
            )
        except (ValueError, OSError, RuntimeError) as error:
            self.error.setText(str(error))
            return
        self.accept()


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
    """Dedicated 5th sidebar page for autonomous execution, workflows, permissions, background runner and reports."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.bg = background_manager()
        self.notifier = NotificationService(self.db, local_callback=lambda t, m: window.alert(m))
        self.manager = ContinuationManager(self.db, notifier=self.notifier)
        self.workflows = WorkflowEngine(self.db, self.manager, notifier=self.notifier)
        self._seen_waiting_runs: set[int] = set()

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

        # Quick Start & Safe Demo Card
        intro_card = card(layout)
        intro_card.addWidget(label("Hızlı başlangıç (güvenli deneme)", "accent"))
        intro_text = label(
            "1) AI aracı (Codex, Claude, Gemini vb.) ilerlemesini ve devam komutunu kaydeder.  "
            "2) İstek burada onay bekler; istersen düzenleyip onaylarsın.  "
            "3) Yeniden başlatma sonrasında aynı oturum bir kez devam eder."
        )
        intro_text.setWordWrap(True)
        intro_card.addWidget(intro_text)
        row(
            intro_card,
            button("Güvenli demo oluştur", self.create_safe_demo, "primary"),
            button("MCP yapılandırmasını kopyala", self.copy_mcp_config),
            None,
        )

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
        row(
            runs_card,
            label("Bekleyen devam istekleri ve çalışmalar", "accent"),
            None,
            button("Yenile", self.refresh),
        )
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
            button("Düzenle", self._modify_run),
            button("Reddet / İptal et", self._cancel_run),
            button("Raporu gör", self._show_report),
            None,
        )

        # Step-DAG Workflows Card
        wf_card = card(layout)
        row(wf_card, label("İş akışları", "accent"), None)
        self.workflows_tree = QTreeWidget()
        self.workflows_tree.setRootIsDecorated(False)
        self.workflows_tree.setMinimumHeight(120)
        self.workflows_tree.setHeaderLabels([tr("ID"), tr("Ad"), tr("Durum"), tr("Adımlar"), tr("Yeniden başlatma")])
        self.workflows_tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.workflows_tree.header().setStretchLastSection(True)
        self.workflows_tree.currentItemChanged.connect(self._show_selected_workflow)
        wf_card.addWidget(self.workflows_tree)
        self.workflow_detail = QPlainTextEdit()
        self.workflow_detail.setReadOnly(True)
        self.workflow_detail.setMaximumHeight(90)
        wf_card.addWidget(self.workflow_detail)
        row(
            wf_card,
            button("Başlat", self._start_workflow, "primary"),
            button("Duraklat", self._pause_workflow),
            button("Devam et", self._resume_workflow),
            button("İptal et", self._cancel_workflow),
            button("Raporu gör", self._show_workflow_report),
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
        events_grid = QGridLayout()
        self.event_checks: dict[str, QCheckBox] = {}
        for idx, ev in enumerate(NotificationEvent):
            chk = QCheckBox(tr(EVENT_LABELS[ev]))
            chk.clicked.connect(lambda checked, key=ev.value: self._toggle_event(key, checked))
            self.event_checks[ev.value] = chk
            events_grid.addWidget(chk, idx // 2, idx % 2)
        notif_card.addLayout(events_grid)

        layout.addStretch()
        self.refresh()

        # Live GUI coordination timer (paused during --smoke-test)
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(3000)
        self.live_timer.timeout.connect(self.poll_live)
        if "--smoke-test" not in sys.argv:
            self.live_timer.start()

    def translate(self):
        self.runs_tree.setHeaderLabels([tr("ID"), tr("AI aracı"), tr("Oturum"), tr("Durum"), tr("Mod")])
        self.workflows_tree.setHeaderLabels([tr("ID"), tr("Ad"), tr("Durum"), tr("Adımlar"), tr("Yeniden başlatma")])
        self.grants_tree.setHeaderLabels([tr("ID"), tr("AI aracı"), tr("İzin seviyesi"), tr("Kullanım"), tr("Durum")])
        for ev in NotificationEvent:
            self.event_checks[ev.value].setText(tr(EVENT_LABELS[ev]))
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

    def poll_live(self):
        """Poll for new MCP/CLI approval requests and advance active workflows safely."""
        try:
            waiting = self.manager.list_runs(states=[RunState.WAITING_FOR_APPROVAL.value], limit=20)
            new_alerts = 0
            for run in waiting:
                if run["id"] not in self._seen_waiting_runs:
                    self._seen_waiting_runs.add(run["id"])
                    new_alerts += 1
            if new_alerts:
                self.window.alert(
                    tr("{count} yeni AI devam isteği onay bekliyor.", count=new_alerts)
                )
            if self.db.get("autonomy_enabled", False) and not self.db.get(
                "autonomy_emergency_stop", False
            ):
                self.workflows.tick_active(
                    interactive_session=True,
                    desktop_available=not bool(self.window.desktop.unavailable),
                    test_mode=bool(self.db.get("test_mode", True)),
                )
            if self.window.stack.currentIndex() == 4:
                self.refresh()
        except Exception:
            pass

    def create_safe_demo(self):
        """Create a harmless local checkpoint, waiting continuation and 2-step demo workflow."""
        demo_dir = Path.home()
        if not demo_dir.is_dir():
            demo_dir = Path.cwd()
        cp = memory.save_v2(
            self.db,
            {
                "project_path": str(demo_dir),
                "project_name": "DeskRelay Demo",
                "agent_name": "DemoAgent",
                "session_id": f"demo-{stamp().replace(' ', '-').replace(':', '')}",
                "objective": "Safe interactive walkthrough of DeskRelay Autonomy",
                "completed_tasks": ["Created demo checkpoint"],
                "remaining_tasks": ["Review, modify or cancel this request"],
                "next_action": "Inspect the command card below",
            },
        )
        spec = validate_spec(
            {
                "agent_name": "DemoAgent",
                "session_id": f"demo-{cp['checkpoint_id']}",
                "argv": [sys.executable, "-V"],
                "project_dir": str(demo_dir),
                "continuation_prompt": "Harmless demo command (prints Python version only).",
            }
        )
        prop_id = memory.attach_proposal(self.db, cp["checkpoint_id"], spec)
        run = self.manager.create_run(prop_id, execution_mode=ExecutionMode.MANUAL, actor="demo")
        self._seen_waiting_runs.add(run["id"])
        self.workflows.create_workflow(
            "Demo Workflow",
            demo_dir,
            {
                "steps": [
                    {
                        "key": "check_python",
                        "title": "Check Python version",
                        "type": "command",
                        "payload": {"argv": [sys.executable, "-V"], "cwd": str(demo_dir)},
                    },
                    {
                        "key": "done_note",
                        "title": "Finish notification",
                        "type": "power_action",
                        "depends_on": ["check_python"],
                        "condition": {"type": "on_success"},
                        "payload": {"action": "notify"},
                    },
                ]
            },
            max_restarts=0,
        )
        self.refresh()
        QMessageBox.information(
            self,
            "DeskRelay",
            tr("Güvenli demo oluşturuldu. Aşağıdaki listeden inceleyebilir, düzenleyebilir veya iptal edebilirsin."),
        )

    def copy_mcp_config(self):
        exe = sys.executable if not getattr(sys, "frozen", False) else sys.executable
        args = ["--mcp"] if getattr(sys, "frozen", False) else [str(Path(__file__).resolve().parents[3] / "launch.py"), "--mcp"]
        snippet = {
            "mcpServers": {
                "deskrelay": {
                    "command": exe,
                    "args": args,
                    "env": {"DESKRELAY_AGENT_TOKEN": "<DESKRELAY_AGENT_TOKEN>"},
                }
            }
        }
        QApplication.clipboard().setText(json.dumps(snippet, indent=2))
        QMessageBox.information(self, "DeskRelay", tr("MCP yapılandırması panoya kopyalandı."))

    def refresh(self):
        self.enabled_switch.setChecked(bool(self.db.get("autonomy_enabled", False)))
        current_mode = self.db.get("autonomy_mode", ExecutionMode.MANUAL.value)
        self.mode_box.blockSignals(True)
        idx = self.mode_box.findData(current_mode)
        self.mode_box.setCurrentIndex(idx if idx >= 0 else 0)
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
        selected_run = self._selected_run_id()
        self.runs_tree.clear()
        for run in self.manager.list_runs(limit=50):
            if run["state"] == RunState.WAITING_FOR_APPROVAL.value:
                self._seen_waiting_runs.add(run["id"])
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
            if selected_run == run["id"]:
                self.runs_tree.setCurrentItem(item)

        # Workflows
        selected_wf = self._selected_workflow_id()
        self.workflows_tree.clear()
        for wf in self.workflows.workflow_history(limit=30):
            done_count = sum(1 for s in wf["steps"] if s["state"] == "completed")
            item = QTreeWidgetItem(
                self.workflows_tree,
                [
                    str(wf["id"]),
                    wf["name"],
                    tr(WORKFLOW_STATUS_LABELS.get(wf["status"], wf["status"])),
                    f"{done_count}/{len(wf['steps'])}",
                    f"{wf['restarts_used']}/{wf['max_restarts']}",
                ],
            )
            item.setData(0, Qt.UserRole, wf["id"])
            if selected_wf == wf["id"]:
                self.workflows_tree.setCurrentItem(item)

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

        prefs = self.notifier.prefs()
        self.local_notif.setChecked(bool(prefs.get("local_enabled", True)))
        events_cfg = prefs.get("events", {})
        for ev_key, chk in self.event_checks.items():
            chk.blockSignals(True)
            chk.setChecked(bool(events_cfg.get(ev_key, True)))
            chk.blockSignals(False)

    def _toggle_event(self, key: str, checked: bool):
        prefs = self.notifier.prefs()
        events = dict(prefs.get("events", {}))
        events[key] = bool(checked)
        self.notifier.save_prefs({"events": events})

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

    def _selected_workflow_id(self):
        item = self.workflows_tree.currentItem()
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

    def _show_selected_workflow(self):
        wid = self._selected_workflow_id()
        if wid is None:
            self.workflow_detail.clear()
            return
        wf = self.workflows.get_workflow(wid)
        if not wf:
            self.workflow_detail.clear()
            return
        lines = [
            f"{s['key']} ({s['type']}) · {s['state']}"
            + (f" — {s['error_summary']}" if s["error_summary"] else "")
            for s in wf["steps"]
        ]
        self.workflow_detail.setPlainText("\n".join(lines))

    def _approve_run(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        try:
            self.manager.approve_run(rid, actor="user")
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

    def _modify_run(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        run = self.manager.get_run(rid)
        if not run or not run.get("proposal_id"):
            return
        prop = memory.get_proposal(self.db, run["proposal_id"])
        if not prop:
            return
        dlg = _ModifyProposalDialog(self, prop)
        if dlg.exec() == QDialog.Accepted and dlg.validated_spec is not None:
            spec = dlg.validated_spec
            self.modify_proposal_and_requeue(prop["id"], spec)
        dlg.deleteLater()

    def modify_proposal_and_requeue(self, proposal_id: int, spec) -> dict:
        """Update proposal command, invalidate prior approvals, and queue a new approval run."""
        with self.db.transaction():
            self.db.db.execute(
                """UPDATE continuation_proposals
                   SET executable=?, argv_json=?, working_dir=?, prompt=?,
                       requires_desktop=?, requires_network=?, status='proposed',
                       approval_digest='', updated_at=?
                   WHERE id=?""",
                (
                    spec.executable,
                    json.dumps(list(spec.argv), ensure_ascii=False),
                    spec.working_dir,
                    spec.continuation_prompt,
                    int(spec.requires_desktop),
                    int(spec.requires_network),
                    stamp(),
                    int(proposal_id),
                ),
            )
        self.manager.invalidate_proposal_runs(proposal_id, reason="command_modified")
        new_run = self.manager.create_run(
            proposal_id, execution_mode=ExecutionMode.MANUAL, actor="user"
        )
        self._seen_waiting_runs.add(new_run["id"])
        self.refresh()
        return new_run

    def _cancel_run(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        try:
            self.manager.cancel_run(rid, actor="user")
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

    def _start_workflow(self):
        wid = self._selected_workflow_id()
        if wid is None:
            return
        try:
            self.workflows.start_workflow(wid, test_mode=bool(self.db.get("test_mode", True)))
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

    def _pause_workflow(self):
        wid = self._selected_workflow_id()
        if wid is not None:
            self.workflows.pause_workflow(wid)
            self.refresh()

    def _resume_workflow(self):
        wid = self._selected_workflow_id()
        if wid is not None:
            self.workflows.resume_workflow(wid)
            self.refresh()

    def _cancel_workflow(self):
        wid = self._selected_workflow_id()
        if wid is not None:
            self.workflows.cancel_workflow(wid)
            self.refresh()

    def _show_report_dialog(self, report: dict):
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

    def _show_report(self):
        rid = self._selected_run_id()
        if rid is None:
            return
        try:
            self._show_report_dialog(build_execution_report(self.db, run_id=rid))
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

    def _show_workflow_report(self):
        wid = self._selected_workflow_id()
        if wid is None:
            return
        try:
            self._show_report_dialog(build_execution_report(self.db, workflow_id=wid))
        except Exception as error:
            QMessageBox.warning(self, "DeskRelay", str(error))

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
