# SoundDrop

Extract a video's full soundtrack on Windows, preview it in your browser and save it as **MP3**, M4A or WAV. Local files stay on your computer. Optional YouTube mode contacts YouTube and its media servers.

## Run on Windows

1. Install [Python 3.11 or newer](https://www.python.org/downloads/windows/) and [FFmpeg](https://ffmpeg.org/download.html) with the MP3 encoder `libmp3lame`. Put `ffmpeg.exe` and `ffprobe.exe` on your Windows `PATH`.
2. [Download SoundDrop.pyzw](https://github.com/Ali91154216138/SoundDrop/raw/refs/heads/main/download/SoundDrop.pyzw). Double-click it or run `py SoundDrop.pyzw` in its folder. The app opens a local page in your default browser.
3. Choose **Video file**, drop in a video, select **MP3** and click **Extract**. Preview the result and download it before quitting.

For **YouTube link** mode, also put [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [Node.js 22 or newer](https://nodejs.org/) on `PATH`, then reopen SoundDrop. The optional **Faster for speech** setting produces a 96 kbps mono MP3. It keeps music and background sounds in the mix.

**From source** — Choose **Code → Download ZIP**, extract the folder and double-click `SoundDrop.pyw`. Keep `SoundDrop.html` and `multi.py` beside it. Run `py build.py` to rebuild the download from those three files.

## Limits and testing

- Use media you have permission to download and convert. Link mode supports individual public recordings. Live streams, playlists and sign-in are unsupported. Site changes can break extraction.
- Local files need a readable audio stream and enough temporary disk space. The input limit is 24 GiB. Quit the app to clear temporary audio.
- Tested both Windows launchers without a browser using a generated video. Checks covered all three exports, audio preview requests and rejection of silent videos with no audio stream. A local test server simulated a link and a repeat export. Live YouTube, the installed yt-dlp executable and browser interaction remain untested.

Dependencies are installed separately. The tested yt-dlp build includes [EJS](https://github.com/yt-dlp/ejs), David Bonnet’s astring (MIT) and Meriyah by KFlash and contributors (ISC).
