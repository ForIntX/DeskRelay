# Playback completion on Windows and Linux

## Monitor an open video

1. Play a video in your browser or media player.
2. Open **After jobs finish → Media**. DeskRelay reads Windows system media sessions or Linux MPRIS. No URL or browser setup is required.
3. Check the selected title. DeskRelay suggests a browser stream when it is the only playing session and has usable timing data. If several sessions are playing, choose the one to monitor.
4. Add the video to the queue, review the action and delay, and start monitoring with **Test mode** enabled. This skips power actions. Commands entered as jobs still run.

Some browsers expose only one tab. Windows sessions with indistinguishable identities are disabled. Turn off repeat to monitor a single video. The timer waits for every queued job to finish.

## What happens during autoplay

DeskRelay monitors the selected video using live playback time anchored to reported MPRIS or GSMTC positions. After observed playback progress reaches the end window (including brief autoplay countdown pauses slightly short of the container duration, frozen OS timestamps, cleared metadata on stop, or a dropped session while the browser process remains open), switching to the next video or a pre-roll ad verifies completion and latches the job as finished. Closing the browser, enabling repeat, looping back to zero on the same track, or changing videos before the end window still cancels monitoring without dispatching an action.

### Extra YouTube end check

For a selected Chrome or Chromium session on Linux, DeskRelay can also read the visible YouTube player through AT-SPI. On Windows, it tries UI Automation for Edge and Chrome. Keep the video in the active tab of its browser window. You can put DeskRelay in the tray. There is no extension, link to paste or browser debugging port for this check.

DeskRelay looks for a matching YouTube watch page while the video is playing. If system metadata resets at the end, it checks for an explicit transition from playing to ended on the same document, player and video ID. It also requires recent uninterrupted progress in the system media session. The browser check uses local accessibility data, including the document title and URL. It does not save the URL, send browser data over the network or log video identifiers.

Windows sometimes leaves its media position unchanged while the video plays. In this case DeskRelay checks the same player's seek slider during playback and again after an explicit end. The maximum must match the selected duration within rounding tolerance, and the slider must reach that maximum. The system timestamp and playback speed are used to reject early or late transitions. A clock or a missing session cannot start the countdown on its own.

If the Linux accessibility service restarted while Chrome was running, save your tabs and quit the browser completely before trying again. A browser process started before the service restarted may still expose playback without exposing the player.

This check depends on what the browser exposes. Background tabs, duplicate matches, ads, inaccessible controls, changed player markup or an immediate page change can prevent verification. A matching URL alone cannot confirm completion.

Some versions of Chrome and Edge can clear the timeline or switch tracks before reporting a final position. DeskRelay cannot infer the end from elapsed time, a pause, a closed tab or a new title. It cannot reliably identify a playlist boundary or count videos from those signals.

When a transition in the final seconds leaves the outcome unclear, DeskRelay may ask whether the video finished. Choose **Video finished, continue** only if you saw the selected video finish. Closing the dialog cancels monitoring. Without a verified end or explicit confirmation, the action remains blocked.

## Optional single-video player

For a YouTube video that does not report a reliable stop, **Media → Open link** opens a separate player in the default browser. Paste a YouTube URL, start playback and add only the **YouTube · DeskRelay** row. Keep that page open while monitoring.

The player uses the [YouTube IFrame Player API](https://developers.google.com/youtube/iframe_api_reference). It uses only the video ID. Playlist and timestamp parameters are discarded. Embedding restrictions, live streams, ads, sign-in requirements and throttling can prevent verification. Closing the page never confirms completion.

Only opening a link starts a temporary HTTP listener on 127.0.0.1. The page has a one-use address. DeskRelay checks the origin, session key, video ID and observation sequence. The page can submit playback observations only. The listener expires on completion, disconnection or inactivity.

## Interactive checks

Use **Test mode** throughout. Record the OS, browser version, build and observed result.

- [ ] Try a short video in Chrome, Edge and Firefox. Check selection with one and multiple playing sessions.
- [ ] Pause, seek, buffer, change speed and close the tab. No action should start from these events alone.
- [ ] With a visible YouTube watch page, check the log for `browser player bound during playback`. When the extra check succeeds, the log records `media end verified by bound browser player`. Neither message should contain a video title or URL.
- [ ] Repeat with two browser windows showing the same video. An ambiguous match must never count as browser evidence.
- [ ] Allow autoplay to advance. Verify one countdown after a confirmed end. If the end is unclear, verify that the countdown stays blocked until confirmation.
- [ ] Dismiss a confirmation and select another video. Verify that the previous session is no longer queued.
- [ ] Run the [Windows checklist](windows-smoke.md) or the [Linux checklist](linux-smoke.md).
d