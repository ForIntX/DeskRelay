"""Best-effort labels for running tools. Never return command arguments."""

import re

import psutil

TOOLS = {
    "İndirme": {"wget", "wget2", "aria2c", "yt-dlp", "youtube-dl"},
    "Derleme": {"make", "gmake", "ninja", "msbuild", "xcodebuild", "npm run build"},
    "Dosya aktarımı": {"curl", "rsync", "scp", "sftp", "rclone", "robocopy", "xcopy", "cp"},
    "Medya işleme": {"ffmpeg", "handbrakecli"},
    "Arşiv": {"tar", "zip", "unzip", "7z", "7zz", "gzip", "pigz", "xz"},
}
LABELS = {name: label for label, names in TOOLS.items() for name in names}
BUILD_COMMANDS = {
    "cmake": {"--build"},
    "cargo": {"build", "rustc"},
    "go": {"build"},
    "dotnet": {"build", "publish"},
    "flutter": {"build"},
    "gradle": {"build", "assemble"},
    "mvn": {"package", "compile"},
}
SCRIPTS = {"bash", "sh", "zsh", "pwsh", "powershell", "node", "ruby", "perl", "python"}
INTERACTIVE = SCRIPTS | {
    "fish",
    "login",
    "tmux",
    "screen",
    "vim",
    "nvim",
    "nano",
    "top",
    "htop",
    "less",
}
PACKAGE_MANAGERS = {"npm", "pnpm", "yarn"}


def command_label(tool, args):
    if tool == "node" and args:
        wrapper = re.split(r"[/\\]", args[0])[-1].lower()
        manager = {"npm-cli.js": "npm", "pnpm.cjs": "pnpm", "yarn.js": "yarn"}.get(wrapper)
        if manager:
            tool, args = manager, args[1:]
    if tool in PACKAGE_MANAGERS:
        if args[:2] == ["run", "build"] or (tool != "npm" and args[:1] == ["build"]):
            return "Derleme"
        if args[:1] in (["install"], ["ci"], ["add"]):
            return "Paket kurulumu"
    if args and args[0] in BUILD_COMMANDS.get(tool, ()):
        return "Derleme"
    if tool == "python" and args[:2] == ["-m", "yt_dlp"]:
        return "İndirme"
    if tool == "python" and args[:3] == ["-m", "pip", "install"]:
        return "Paket kurulumu"
    if (
        tool in SCRIPTS
        and args
        and (
            not args[0].startswith("-")
            or args[0].lower() in {"-c", "-m", "-file", "-command", "-e"}
        )
    ):
        return "Betik"
    return ""


def process_label(process, name, age):
    tool = name.lower().removesuffix(".exe")
    if tool in LABELS:
        return LABELS[tool]
    if re.fullmatch(r"python\d+(\.\d+)?", tool):
        tool = "python"
    try:
        if tool in SCRIPTS or tool in BUILD_COMMANDS or tool in PACKAGE_MANAGERS:
            label = command_label(tool, process.cmdline()[1:4])
            if label:
                return label
        # An attached terminal alone does not indicate a finite job.
        if (
            age >= 60
            and hasattr(process, "terminal")
            and tool not in INTERACTIVE
            and process.terminal()
        ):
            return "Terminal"
    except (psutil.Error, OSError, UnicodeError):
        pass
    return ""
