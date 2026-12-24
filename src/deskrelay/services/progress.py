"""Display estimates only. Completion always comes from the watcher."""

from math import ceil, isfinite

from ..i18n import tr


def duration(seconds):
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return (f"{hours}:" if hours else "") + f"{minutes:02}:{seconds:02}"


def media_progress(sample):
    if not sample or not sample.duration or sample.position is None:
        return ""
    length, position = sample.duration, sample.position
    if not (isfinite(length) and 0 <= position <= length and length > 0):
        return ""
    if position == length:
        return tr(
            "Duraklatıldı · Bitiş doğrulanmadı."
            if sample.status == "Paused"
            else "Bitiş doğrulaması bekleniyor."
        )
    percent = int(100 * (position / length))
    if sample.status == "Paused":
        return tr("%{percent} · Duraklatıldı", percent=percent)
    if sample.rate and sample.rate > 0 and isfinite(sample.rate):
        seconds = (length - position) / sample.rate
        if isfinite(seconds) and seconds > 0:
            return tr(
                "%{percent} · Yaklaşık {time} kaldı", percent=percent, time=duration(ceil(seconds))
            )
    return tr("%{percent}", percent=percent)
