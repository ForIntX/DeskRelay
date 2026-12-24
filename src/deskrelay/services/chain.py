"""Ordered command jobs. Only the unstarted tail crosses a requested reboot."""

from dataclasses import dataclass
from pathlib import Path

from ..core.jobs import MAX_DELAY_MINUTES, JobCommand
from ..i18n import tr
from .restart import validate


@dataclass(frozen=True)
class Chain:
    steps: tuple
    success: str
    notify_failure: bool
    delay: int
    split: int = 0
    offset: int = 0

    def __post_init__(self):
        if (
            not self.steps
            or self.success not in ("notify", "lock", "sleep", "shutdown")
            or type(self.notify_failure) is not bool
            or type(self.delay) is not int
            or not 0 <= self.delay <= MAX_DELAY_MINUTES * 60 + 59
            or type(self.split) is not int
            or not 0 <= self.split < len(self.steps)
            or type(self.offset) is not int
            or self.offset < 0
            or (self.offset and self.split)
        ):
            raise ValueError(tr("Görev zinciri geçersiz."))
        for task in self.steps:
            validate(task)

    @property
    def total(self):
        return self.offset + len(self.steps)

    @property
    def action(self):
        return "restart" if self.split else self.success

    def continuation(self):
        if not self.split:
            return None
        return {
            "chain": {
                "steps": list(self.steps[self.split :]),
                "success": self.success,
                "notify_failure": self.notify_failure,
                "delay": self.delay,
                "offset": self.split,
            }
        }

    @classmethod
    def from_continuation(cls, data):
        if not isinstance(data, dict) or set(data) != {
            "steps",
            "success",
            "notify_failure",
            "delay",
            "offset",
        }:
            raise ValueError(tr("Görev zinciri geçersiz."))
        if not isinstance(data["steps"], list) or not data["offset"]:
            raise ValueError(tr("Görev zinciri geçersiz."))
        return cls(**{**data, "steps": tuple(data["steps"])})

    def to_workflow_definition(self):
        """Convert this linear Task Chain into a Step-DAG workflow definition."""
        dag_steps = []
        previous = None
        for idx, task in enumerate(self.steps, 1):
            key = f"step_{self.offset + idx}"
            dag_steps.append(
                {
                    "key": key,
                    "title": f"{self.offset + idx}/{self.total} · {Path(task['argv'][0]).name}",
                    "type": "command",
                    "depends_on": [previous] if previous else [],
                    "condition": {"type": "on_success"},
                    "payload": {"argv": list(task["argv"]), "cwd": task["cwd"]},
                }
            )
            previous = key
            if self.split and idx == self.split:
                rst_key = f"restart_after_{idx}"
                dag_steps.append(
                    {
                        "key": rst_key,
                        "title": tr("Yeniden başlat"),
                        "type": "power_action",
                        "depends_on": [previous],
                        "condition": {"type": "on_success"},
                        "payload": {"action": "restart"},
                    }
                )
                previous = rst_key
        if self.success != "notify":
            dag_steps.append(
                {
                    "key": "final_action",
                    "title": self.success,
                    "type": "power_action",
                    "depends_on": [previous] if previous else [],
                    "condition": {"type": "on_success"},
                    "payload": {"action": self.success},
                }
            )
        return {
            "steps": dag_steps,
            "on_failure_action": "notify" if self.notify_failure else "stop",
        }


class ChainStep:
    """CompletionTimer polls steps in order. Never launch before the predecessor succeeds."""

    def __init__(self, task, number, total, previous, store):
        self.task = task
        self.previous = previous
        self.store = store
        self.title = f"{number}/{total} · {Path(task['argv'][0]).name}"
        self.command = None
        self.done = False

    def poll(self):
        if self.done:
            return 0
        if self.previous is not None and not self.previous.done:
            return None
        if self.command is None:
            validate(self.task)
            self.command = JobCommand(self.task["argv"], self.task["cwd"])
        status = self.command.poll()
        if status is None:
            return None
        if status != 0:
            raise RuntimeError(tr("Komut başarısız oldu (çıkış kodu {status}).", status=status))
        self.close()
        self.store.record(self.title, "Adım tamamlandı", finish_monitor=False)
        self.done = True
        return 0

    def close(self):
        if self.command is not None:
            if self.command.tree is not None:
                self.command.tree.close()
            self.command.output.close()
            self.command = None
