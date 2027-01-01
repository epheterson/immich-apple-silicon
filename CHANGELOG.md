# Changelog

## 1.21.2 - 2026-12-31

### Changed
- **A library scan now stops instead of trashing files it couldn't read.** With Immich 4.0 and later, a folder that can't be read (permissions, or an error from a network share) made the scan treat every file under it as missing and move them to the trash. Docker Immich still does this. The accelerator now fails that library's scan with an error naming the folder, and also when none of the library's import folders can be read. If a folder is never meant to be read, add it to the library's exclusion patterns. Files can still be trashed, as in Docker, when only some of a library's import folders are missing or unreadable, when an unmounted drive leaves an empty folder behind, or when a drive drops partway through reading. A library with no import folders now logs this error at each scan.

## 1.21.1 - 2026-12-26

### Fixed
- **External library scans no longer trash photos in subfolders with Immich 4.0.** Immich 4.0's new library scan can't open subfolders on macOS, so it marked every photo and video in them as missing and moved them to the trash. If you run Immich 4.x with an external library, upgrade now and don't empty Immich's trash. After upgrading, run Scan All Libraries under External Libraries, or wait for the nightly scan: files that are still on disk come back with their albums, faces and favorites. Immich removes trashed items for good after 30 days by default, or at the next nightly cleanup if its trash is turned off. Your original files are not touched. The self-test now scans a nested folder.

## 1.21.0 - 2026-12-22

### Added
- **HDR tone mapping on the GPU, off by default.** `immich-accelerator encoding hardware-tonemap on`, or HDR Tone Mapping in Settings, scales and tone maps HDR video with VideoToolbox instead of on the CPU: 7 to 12 times less CPU on iPhone HLG clips, as fast or faster. HDR videos look close to Docker's but not identical (the tone mapping alone is SSIM 0.93 to 0.99 against Immich's), so neither preset turns it on. Thanks @tilianb for the measurements and the filter chain (#228).

### Changed
- **Requires macOS 15 or later.** Homebrew and the menu-bar app's updater won't offer this version on macOS 14. Every Apple Silicon Mac can run macOS 15.
- **mlx 0.33.0** for the Python ML engine, which no longer ships for macOS 14. CLIP embeddings are identical to 0.32.5.

### Fixed
- **Thumbnails that ffmpeg can't decode no longer miss the QuickLook fallback on a busy Mac.** The wrapper could check ffmpeg's errors before they were fully written.

## 1.20.1 - 2026-12-20

### Fixed
- **Slow HEIC thumbnails on network libraries with Immich 4.0.** HEIC and AVIF files are now read in one pass before decoding. Output is unchanged. Thanks @shanegrogan (#225).
- **Update no longer runs under a stuck start.** Thanks @Alberto7131 (#224) and @shanegrogan (#223).

## 1.20.0 - 2026-12-17

### Added
- **Immich 4.0 support.** Immich 4.0 replaces Sharp with its own image library, `@immich/native-core`, and ships it only for Linux. The accelerator now builds it for macOS, installs it with the formula, and gives it to any 4.x server it installs, so thumbnails, HEIC and video keep working. Immich rarely changes this library, so a later 4.x gets the same build, checked to load before the worker starts; if it doesn't load, the worker stays stopped and the log says to upgrade the accelerator. Tested against Immich 4.0.0; earlier versions keep using Sharp as before.

### Fixed
- **A start during an update no longer launches the old worker.** An update now holds a lock from stopping the services until the new version is saved, and a worker start in that window (a watchdog's, or by hand) is turned away instead of running the previous worker against an Immich that may already be upgraded. A split install also refuses to start a worker whose version differs from its Immich, so a failed update can't leave the old worker running against a newer database. Thanks to @shanegrogan for working out how his watchdog raced the update and for suggesting both (#221).

## 1.19.3 - 2026-12-16

### Fixed
- **A failed or interrupted Immich server update no longer breaks the installed version.** The new server and build data are prepared alongside the working ones, checked for their geodata and core plugin, and swapped in only once complete. A download whose connection drops is retried, a layer that can't be fetched fails the update instead of leaving build data without its geodata, and an update and a start at the same moment no longer delete each other's files. Thanks to @shanegrogan for the report and for pointing at the right code (#220).
- **Running the test suite on a Mac that runs the accelerator no longer stops its worker.** Two tests reached the real process list and the installed formula; both are now kept to the test's own sandbox.

## 1.19.2 - 2026-12-14

### Changed
- **The menu-bar panel opens with its queue rows already in place.** They used to appear a second or two after the panel opened, growing it under the pointer. The last known numbers now show dimmed right away and come up to full strength when fresh ones arrive. The rows also moved under Worker, whose progress they are, the panel is a little tighter, and the footer's Open Dashboard is gone because the Dashboard row is the link.

### Fixed
- **The dashboard no longer shows a finished queue as "finishing".** A rounding bug held a drained queue's rate at 1/min forever, with "0m left" beside it. Thanks to @truffshuff.
- **Python ML engine:** these apply when the Python engine runs instead of the native one. Thanks to @mmmorks for all three.
  - **A busy engine no longer gives up on requests mid-inference.** The request timeout now covers only the wait for a free slot. Work that has started runs to completion, instead of leaving a thread running with nobody waiting for it, which under load made later requests time out too.
  - **CLIP, faces and text in one request no longer wait for each other's threads.**
  - **Idle models are unloaded when macOS reports memory pressure.** The free-memory figure it used before stays high on a Mac that swaps, so an idle model could hold gigabytes for weeks.

## 1.19.1 - 2026-12-13

### Fixed
- **`uninstall` no longer deletes Immich's files on a fresh install.** A Mac set up with `setup` and no existing Immich keeps the Immich stack's `docker-compose.yml` and `.env` (with the database password), and by default the photo library, inside `~/.immich-accelerator`. `uninstall` said Immich data was not affected and then removed that whole folder. It now keeps the compose folder, the `.env` and the library, names each one at the prompt, and removes the rest. Existing Immich installs were never affected. Thanks to @RxChi1d for the report.
- **A library path that goes through a symlink is watched again.** With `/data` linked to a NAS share (split mode's Option B), a dropped share was never noticed or remounted. Thanks to @RxChi1d.
- **A port written as a number in config.json no longer stops the worker.** `"db_port": 5432` instead of `"5432"` crashed the worker start and took the watcher with it. Thanks to @RxChi1d.
- **On a single-Mac install, the self-test uses the CLIP model Immich is set to** instead of the default models, and `ml-test` names it. Thanks to @RxChi1d.

### Changed
- **New installs get Immich 3.4.2's compose settings**: healthchecks, digest-pinned Postgres and Valkey images, and `shm_size` for the database. The reference `docker/docker-compose.yml` matches it again. Thanks to @RxChi1d.
- **The menu-bar app updates through Sparkle 2.9.5**, which hardens delta updates against a symlink attack.

### Docs
- **Same machine with a NAS library**: mount points that survive a reboot, the autofs idle timeout, and NFS settings, from @RxChi1d's notes.

## 1.19.0 - 2026-11-29

### Added
- **Listen on this Mac only.** Set `"dashboard_host"` or `"ml_host"` to `"127.0.0.1"` in config.json. Any unsupported value also falls back to this Mac only. The default stays `"0.0.0.0"` so phones and Docker Immich can reach it. Thanks to @Talhamehar007.
- **Model downloads are verified** against Hugging Face's published digests, and a corrupt file is fetched again instead of cached. Thanks to @Talhamehar007.

### Changed
- **The Python ML engine runs on Python 3.13** (Homebrew deprecates 3.11). No reindex needed.
- **The menu-bar app uses the macOS 26 look** (Liquid Glass). Unchanged on macOS 14 and 15.
- **The formula uses `post_install_steps`** ahead of Homebrew 7.

### Fixed
- **One failing cycle no longer stops the watcher.** Errors are logged and the next cycle runs, and a failing housekeeping step no longer blocks restarting a crashed worker. Thanks to @Talhamehar007.
- **A slow Immich no longer freezes the dashboard.** Thanks to @mmmorks.
- **`watch` warns when the API key is sent over plain HTTP to another machine.**

## 1.18.4 - 2026-11-28

### Changed
- **The accelerator runs Immich on Node.js 24 instead of 22.** Node 24 is the version Immich itself pins, and Homebrew has deprecated node@22, so `brew upgrade` warned about it on every run (end of life 2027-04-30). The formula now depends on node@24, and `start` switches to it once it is installed. An install that only has node@22 keeps working. A node@24 install that no longer runs, such as one left behind when Homebrew upgraded one of its libraries, is skipped instead of breaking the worker. Thanks to @NorthernMan54 for the report (#208).

### Fixed
- **The watcher no longer crash-loops while the Immich server is still booting.** A split install checks its path mapping against Immich's API before starting the worker, and an Immich that accepts the connection but resets it mid-boot raised an error that killed `watch`. launchd restarted it every ten seconds until Immich answered, leaving a traceback in the log each time. It now treats that the same as an unreachable Immich.

## 1.18.3 - 2026-11-26

### Changed
- **The Python ML engine runs the current mlx (0.32.5) instead of 0.31.1.** From 0.31.2 on, mlx ties its GPU streams to the thread that created them, and the service loaded the CLIP model on one thread and ran it on others, so every newer mlx crashed CLIP with "There is no Stream(...)". All MLX work now runs on one thread. Search embeddings are unchanged (#188). The native engine, the default, is not affected.

## 1.18.2 - 2026-11-22

### Fixed
- **1.18.1 reaches Homebrew.** Its release build could not install the pinned mlx on the build machine's newer Python, so `brew upgrade` stayed on 1.18.0. This release carries the 1.18.1 fix unchanged.

### Changed
- **The bundled Python ML service is synced with upstream immich-ml-metal**, which stops tracking two stray `.DS_Store` files. No behavior change (#203).

## 1.18.1 - 2026-11-22

### Fixed
- **An inference call that never returns no longer stalls the ML service silently.** Every running /predict holds one of four slots, and nothing could take one back from a call that never came back: four of them and the service answered no inference at all, while its health check stayed green, so nothing restarted it. The native engine now exits when an inference call runs past 5 minutes, and the accelerator starts a fresh one within seconds; Immich retries the jobs that were cut off. A first-use model download does not count against the limit. On one M6 under macOS 27.0.1, Apple Vision text recognition never returned while CLIP was running. Thanks to @Funnytaoz for the detailed report and reproduction (#204).

## 1.18.0 - 2026-10-28

### Fixed
- **A Homebrew update no longer stalls a NAS library behind a prompt nobody sees.** macOS asks before a background service reads a network volume, and remembers the answer by the program's signature. The service ran Homebrew's Python, which has no signature macOS can track, so a Python update could put a new prompt on the Mac's screen while every read of the library waited for it: the worker looked healthy and did nothing. The Homebrew service now starts a small launcher, `Immich Accelerator Service`, signed with the project's own certificate; everything the service runs inherits its permission, and macOS keeps it across updates of the accelerator, Python and Node. Existing installs move onto it by themselves on upgrade. **NAS users get one prompt from "Immich Accelerator Service" after this update; click Allow on the Mac's screen (or in System Settings > Privacy & Security > Files & Folders), and that is the last one.** The same applies to Local Network access.

### Added
- **The menu bar app, the dashboard and `status` say when something needs you.** When macOS is holding the library for a permission (told apart from a stuck NAS by whether the mount still answers), or blocking the database connection, or when the worker is paused because the library or database is gone, the menu bar panel leads with what happened and what to click, with a button to the right Privacy & Security pane, and the icon turns amber. The dashboard shows the same as a banner. Before, all of this was in a log file.
- **The dashboard says whether the whole library is done.** A Library card shows thumbnails, search, faces and text across every photo: complete, still processing, or missing work nothing is queued to do, with the photo and video counts. Immich never goes back for work that fell out of its queue (a Redis restart during a big import is enough), and an idle queue looked the same whether the library was finished or forgotten: on the release Mac, 40,162 photos had gone months without search, faces or text. The Apple Silicon engine cards now show only what is running, with rates and time left, and step aside when everything is idle.
- **Missing work is re-queued by itself once a day.** While every Immich queue is idle, the accelerator asks Immich to queue whatever it has not done, metadata first; on a complete library that queues nothing. The **Auto** switch beside Re-queue Missing turns it off. Re-queue Missing now covers metadata too, which is where an asset that never got a thumbnail is usually stuck.

## 1.17.13 - 2026-10-26

### Changed
- **HEIC and RAW thumbnails are much faster, most of all on a NAS.** Each HEIC up to 128 MB is copied to local disk before decoding, because libheif reads it in tens of thousands of tiny pieces and on an SMB share every one is a network round trip (5 HEICs went from 276 s to about 50 s on SMB). The transparency check Immich runs after each HEIC thumbnail reuses the decode instead of running it again. The intermediate TIFF is compressed at deflate level 1 instead of the default, which took most of the decode time. Up to 3 decodes now run at once instead of 1 (`IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY`); that costs about 0.5 GB more peak memory, so lower it on a Mac with little RAM. Together, 20 HEICs from an NFS share took 5 s instead of 97 s, with byte-identical output. Thanks to @hanyuan97 for tracking this down and measuring every step (#196, #197, #198, #199).
- **Hardware video transcodes are about 18% smaller at the same quality.** VideoToolbox has no keyframe interval of its own and got ffmpeg's generic 12 frames when Immich sets none; it now gets 250, the same as x264 and x265 use, so keyframe spacing matches Docker's output. A GOP size set in Immich is still used as is. Thanks to @hanyuan97 (#200).

## 1.17.12 - 2026-10-18

### Fixed
- **Smart Search works in Cyrillic, Chinese, Japanese and with emoji on the Python ML engine.** Its CLIP text tokenizer looked characters up in the vocabulary directly instead of through CLIP's byte encoding, so a search for "мария" failed with a server error. It now encodes text exactly as Immich's own ML container does, token for token, and trims long queries to CLIP's 77-token limit instead of failing. The native engine was not affected. Thanks to @Xa6ep for the clear report (#194).

## 1.17.11 - 2026-10-09

### Added
- **The self-test now runs every kind of work, not just the shims.** On every Immich or accelerator version change, Immich's own code makes a JPEG and an iPhone HEIC thumbnail, reads EXIF metadata, probes a 1 second HDR video, makes its thumbnail and transcodes it to SDR H.264 through the VideoToolbox wrapper, and runs a backup through the pg_dump fix. Once the ML service is up it runs CLIP (image and text), face detection and recognition, and OCR on sample images. Each check names what it expected and what it got. `immich-accelerator selftest` runs it on demand.
- **The CI canary runs only when something changed.** It used to test Immich's latest release on a Mac every six hours regardless. Now a few-second check every hour looks for a new Immich release or a new commit on main, and only that runs the Mac job, which now covers video and backups too, so a breaking Immich release is flagged within about an hour. A failure is reported once, not on every check.

### Fixed
- **The self-test no longer delays the worker or cries wolf on a busy Mac.** It runs beside the worker's start instead of before it, and a run that runs out of time is reported as inconclusive and retried next start, not as a failure. 1.17.10 timed out under heavy load and showed a false "FAILED" in `status`.

## 1.17.10 - 2026-10-08

### Fixed
- **HEIC thumbnails work on Immich 3.3.** Immich 3.3 moved its server to ES modules, and its `import sharp from 'sharp'` loads Sharp's ESM build, which skipped the shim that sends HEVC HEIC files to Homebrew's libvips. Every HEVC HEIC thumbnail then failed with "Support for this compression format has not been built in: HEVC". The shim now catches the ESM import as well. Thanks to @jimmyhuang22 for the precise report and reproduction (#191).
- **Job retries no longer depend on a NestJS detail.** On Immich 3.3 the retry shim only took effect because `@nestjs/bullmq` still loads bullmq the old way. It now catches Immich's own import directly.
- **Thumbnails use native Sharp again, about 3x faster.** The installer read Sharp's version from pnpm's directory name, which also carries a `@types/node` version, so npm was asked for a darwin binary that does not exist, answered "up to date", and installed nothing. Sharp then quietly fell back to its WebAssembly build. The version now comes from Sharp's own `package.json`, a missing binary is an error, and the start-up check treats the WebAssembly fallback as broken, so existing installs repair themselves on the next start.

### Added
- **A self-test whenever either side changes.** The first time a new Immich or accelerator version starts, the accelerator runs Immich's own thumbnail code on a small HEVC HEIC and checks that Sharp is native and every shim reaches what it patches. A failure is logged with what broke, shown in `immich-accelerator status`, and re-checked on every start until it passes; the worker still starts. Run it any time with `immich-accelerator selftest`.
- **A canary against Immich's latest release.** Every six hours CI runs the same self-test against the newest Immich on Apple Silicon and opens an issue if it fails, so an upstream change surfaces the day it ships.

## 1.17.9 - 2026-10-07

### Fixed
- **Downloads are checked before they are used.** Server layers pulled from the registry must match their content digest, the jellyfin-ffmpeg download must match the checksum GitHub publishes for the same release, and a model file from the ONNX zoo must arrive at its full size. Before, a corrupted or truncated download could be installed, and a truncated model file stayed broken because it was never fetched again.
- **Tarball extraction always refuses unsafe paths.** Importing a server tarball, its build data, or the server layers from the registry kept an unfiltered fallback for Pythons older than 3.11.4. The accelerator always runs on Homebrew's Python 3.11, so the fallback is gone and every extraction uses Python's safe tar filters.
- **The ML service refuses images too large to decode.** A small file can declare a canvas that decodes to gigabytes. Anything over about 179 megapixels is now rejected before decoding, the same limit Immich's own ML container enforces.
- **The dashboard can't be driven by another website.** Its requeue button now refuses requests sent from other sites, and an unrecognized Immich API failure shows the error type on the page while the full message goes to the log.

## 1.17.8 - 2026-10-06

### Changed
- **Release downloads can be verified.** The native ML bundle and the menu-bar app now carry GitHub build-provenance attestations, and the bundle ships with an SBOM of its Swift packages. Check one with `gh attestation verify <file> --repo epheterson/immich-apple-silicon`.
- **The repository is watched for supply-chain problems.** Every GitHub Action is pinned to a commit, each workflow token has only the permissions its job needs, Dependabot opens a pull request only when a security advisory affects an action or Swift package (never mlx-swift, which has to pass the real-model gate first), CodeQL scans the Python and Node code, and an OpenSSF Scorecard badge is in the README.

### Fixed
- **1.17.7's notes understated the first face after upgrading.** Compiling the face model for CoreML takes about ten seconds with the onnxruntime in the release bundle, not about a second. It happens once; later starts reuse the compiled model.

## 1.17.7 - 2026-10-04

### Fixed
- **Smart Search's default model now runs on the GPU.** The native engine had left the default CLIP model on the CPU, although the documentation said GPU. On an M4 an image now embeds in 12 ms instead of 23, about twice as many per second under load, with a third of the CPU time, so thumbnails and other jobs get more of the CPU. The embeddings are identical, so nothing needs re-indexing. The SigLIP models already ran on the GPU. Reported by [@gnattu](https://github.com/gnattu) ([#186](https://github.com/epheterson/immich-apple-silicon/issues/186)).

- **Face recognition runs on the Neural Engine through CoreML.** On the CPU it was the heaviest thing the ML service did, about 16 W while faces were processed. On an M4 a photo's faces are now embedded in 25 ms instead of 72, using a sixteenth of the CPU time, with the same embeddings, so existing face clusters are unaffected. The first face after an upgrade compiles the model for CoreML, about a second, and the compiled model (about 330 MB) is kept for later starts.

### Changed
- **The ML documentation now says what runs where, as measured.** Other models from Immich's model list run on the CPU through onnxruntime, and OCR uses the CPU as well as the Neural Engine.

## 1.17.6 - 2026-09-29

### Fixed
- **Asking for a model that doesn't exist no longer leaves an empty folder behind.** A valid model name with no model behind it failed on its first download and left an empty folder in the native engine's cache for good. Now, if nothing arrived, the engine removes the folder it created, for the ONNX files and the SigLIP weights alike. A real model that was cut off partway keeps its files, so a retry only fetches what is missing.

### Changed
- **The native engine's cache location can be changed** with `IMMICH_ML_NATIVE_CACHE`. The default is still `~/.cache/immich-ml-native`. The `zootest` and `fullbench` harnesses default to a scratch cache that is removed on exit.
- **Release gates and parity runs clean up the models they download.** `scripts/native-ml-preflight.py` downloads into a throwaway cache and removes it afterwards, including when the run is interrupted or its ssh session drops. It used to fill the service's own cache with every SigLIP model it tested, tens of GB on a machine that serves one model. `scripts/ml-preflight.py` takes `--clip-model` to gate the open_clip path on a SigLIP model, downloads it into a throwaway Hugging Face cache, and fails if the service fell back to the default model instead of loading it. The `scripts/ml-parity.py` instructions no longer leave a Docker volume or a model cache behind.

## 1.17.5 - 2026-09-28

### Fixed
- **A split install's worker follows a server upgrade within 30 seconds instead of five minutes**, so it no longer runs the old version against a freshly migrated database. If the new server build can't be downloaded, the worker stays stopped and retries after five minutes.

## 1.17.4 - 2026-09-27

### Fixed
- **When macOS blocks the accelerator from your network, it now says so.** On recent macOS a background service needs Local Network permission to reach other machines on your network, and an upgrade can ask for it again. Until someone clicks Allow, a split install cannot reach its database, and the only message was "Postgres and Redis not answering", which sends you to check the NAS. `status` now checks from the terminal you run it in, which macOS does not restrict: if the database answers there but not for the service, it says macOS is blocking the service and where to allow it. The watcher's log gives the same hint when it can tell from how the connection failed.

### Changed
- **The encoder documentation now says what hardware encoding actually trades.** It said quality "often goes the other way" with VideoToolbox, which is true only against Immich's default x264 preset, `ultrafast`. At `veryfast`, x264 makes files 2.1 to 4.8 times smaller than VideoToolbox at the same quality, for 7 to 13 times the CPU. So hardware trades storage for CPU, usually the right trade on a Mac also running Immich's other jobs, and `docs/usage.md` now says which comparison each claim holds for. Measured by [@RxChi1d](https://github.com/RxChi1d) across 99 encodes ([#162](https://github.com/epheterson/immich-apple-silicon/issues/162)), and reproduced in direction on an M4.

## 1.17.3 - 2026-09-27

### Fixed
- **Smart search on the SigLIP models embedded most photos differently from Immich.** Immich's own ML service resizes the short side and center-crops every image before embedding it, for every model. Both of our engines instead read the SigLIP and SigLIP2 model configs, which ask for the image to be stretched to a square, so a portrait or landscape photo was embedded as a distorted version of itself. A library indexed by Immich and then extended by the accelerator ended up with two halves that did not agree, and search ranked across them badly. Both engines now shape images exactly the way Immich does. Measured against Immich's ML container on real portrait photos, the native engine went from 0.949 average similarity (0.818 at worst) to 0.998, and the Python engine from 0.937 (0.810 at worst) to an exact match. If Immich's own ML service indexed your library, there is nothing to do. If the accelerator indexed it while set to a SigLIP model, re-run Smart Search for all assets from Administration > Jobs so older and newer photos match. The default model and other non-SigLIP models were never affected. Native engine fix by [@varialflip](https://github.com/varialflip) ([#181](https://github.com/epheterson/immich-apple-silicon/pull/181)).

### Changed
- **`scripts/ml-parity.py` tells you to start its reference container with `--rm`,** so stopping the comparison also removes it instead of leaving it exited on the machine. The model cache volume still persists on purpose, and the docstring now says how to remove that too.

## 1.17.2 - 2026-09-20

### Fixed
- **A split install could follow the wrong Immich and quietly break its worker.** When the accelerator runs against an Immich on another machine, a container left over on the Mac itself was still consulted first for the version to match. On a Mac that had been set up locally before moving to a split install, those old containers restarting was enough: a healthy worker was rewritten down to the older container's version, then crash-looped against the real Immich's database. Nothing reported it, because afterwards both the recorded and the detected version agreed with each other and neither was the one that mattered. The version now comes from the Immich the install is configured against and nothing else, `update` works on a Mac with no Docker at all, and server files copied from a local container are checked to be the version they claim. A rollback is followed rather than refused, and says so. Reported and fixed by [@RxChi1d](https://github.com/RxChi1d) ([#178](https://github.com/epheterson/immich-apple-silicon/pull/178)).

## 1.17.1 - 2026-09-11

### Fixed
- **The watcher started a throwaway process every 30 seconds on most Macs.** Working out which mount holds your library sometimes needs the path resolved, and that has to happen in a child process because resolving a path on a mount whose server has gone away never returns. A check existed to skip that work when no network mount could plausibly be the answer, but it asked whether the Mac had any network mount at all rather than whether one could cover your library. Anything that mounts a share in the background satisfies it forever: OrbStack keeps one permanently, as does a Time Machine destination or any connected NAS. A library on a local disk therefore paid for a resolution that was thrown away, about 119 times an hour, indefinitely. The answer is now remembered until the set of mounts changes, which is the only thing that can change it. Measured on an M4 with an OrbStack mount present: ten cycles, ten processes before, one after. Reported by [@beachmeat](https://github.com/beachmeat) ([#176](https://github.com/epheterson/immich-apple-silicon/issues/176)).

## 1.17.0 - 2026-08-31

### Changed
- **Smart search is faster on the SigLIP models.** The engine that serves SigLIP and SigLIP2 ran one image per forward pass, so a bulk smart-search job paid the per-call dispatch cost on every photo. Images arriving at the same time are now gathered into a single pass, which is where the speed-up comes from: the contributor measured 3 to 4 times the throughput on a bulk job. Models that run on the MLX path, including the default, are unaffected because they were never on this path. By [@yppy](https://github.com/yppy) ([immich-ml-metal#7](https://github.com/epheterson/immich-ml-metal/pull/7)).

## 1.16.1 - 2026-08-26

### Fixed
- **`compare` could hang forever on a video ffmpeg cannot decode.** Frame extraction ran with no timeout. Now bounded at 120 seconds.
- **Setup could hang while checking the Node version.** `node --version` ran unbounded and unguarded, and a node that failed printed `Node.js:` followed by nothing. Now bounded at 10 seconds, and a failure says so.
- **`setup --url ...` crashed when run from a script.** With stdin not a terminal the first Postgres prompt raised `EOFError` and setup exited with a traceback instead of taking the default it had printed. Non-interactive setup works now.
- **`status` said "running" whichever ML engine was running.** When the native engine cannot start, the accelerator falls back to the slower Python one. It says so once, in a line that scrolls past, and every `status` afterwards reported only "running" — so a Mac could serve every request from the fallback engine indefinitely with nothing on screen saying so. `status` now names the engine it found, and says plainly when that is not the one you configured. The engine is read from the process table rather than from the configured preference, which still says "native" while the fallback is what answers.

### Changed
- **The install path has tests.** Uninstall and the two functions that install software had no coverage. Fourteen tests now cover the cases where a mistake is destructive and silent: declining or running with no terminal never deletes your data and never installs anything, a Homebrew install never removes Homebrew's own ML environment, and launchd is unloaded before its configuration is deleted.

## 1.16.0 - 2026-08-25

### Added
- **A Library pane in Settings**, and five panes in place of three: General, Services, Transcoding, Library, Diagnostics. Library shows where your photos are, how that directory is mounted, and whether it is reachable right now.
- **Reconnect SMB shares at launch**, in Settings under Library. Remembers the SMB shares mounted when you turn it on, and reconnects any that have gone missing the next time the app starts. Automounts like Time Machine's are deliberately left alone, and turning it off forgets the list rather than remounting something you unmounted on purpose.
- **`scripts/ml-parity.py`.** Sends the same images to Immich's own container and to whichever engines you name, then reports cosine similarity for search, box overlap for faces, and the text each one read. Every machine learning figure in these notes comes from it rather than from an assertion.

### Fixed
- **A CLIP model swap could corrupt a request that was already running.** Switching models unloaded the outgoing one by clearing its fields, but another request may still have been holding that exact instance and be mid-inference against it, which surfaced as `TypeError: 'NoneType' object is not callable` under concurrent load. A slow-loading fallback model widens the window enough to hit in practice. Unloading now only releases the shared slot and lets normal refcounting free the model once every in-flight request has finished. By [@lesurJ](https://github.com/lesurJ) ([#170](https://github.com/epheterson/immich-apple-silicon/pull/170)).
- **The menu bar app never upgraded the CLI core.** `brew outdated`, asked about a named formula, exits non-zero when that formula *is* the outdated one, and the update check treated any non-zero exit as "nothing to do". So it reported no upgrade available in exactly the case where one was, and an app kept current by Sparkle went on running whatever core it had, silently and indefinitely.
- **On a Mac carrying both Homebrew prefixes, half the accelerator looked in the wrong one.** `/usr/local` is where an x86 Homebrew installs, and a Mac migrated from Intel can have both it and `/opt/homebrew`. Four separate lookups decided which one held this install, by three different rules. The untrusted-tap warning asked the wrong `brew` and stayed silent; the native ML engine was not found and the slower Python fallback was used with nothing in the log to say why; and the upgrade check could read the other tree's version, decide it had been downgraded, and stop every service on a loop that launchd restarted forever. All four now derive from one answer: where the running code actually is.
- **A pidfile could be deleted while the service it names is healthy.** Rewriting one truncated it in place, leaving it empty on disk for an instant. `watch`, `status` and the menu bar app all read these files, the app every three seconds, and a read landing in that instant deleted the file: the service was reported stopped, `stop` became a no-op that orphaned it, and the next `start` collided on port 3003. Writes are now atomic.
- **A failed "Trust" in Settings left a red error on screen after a later one succeeded**, on every pane rather than the one it came from, and an unrelated success notice could sit beside a real failure in the same window.

### Changed
- **Face parity figures are now measured at the overlap threshold detection benchmarks use.** Two boxes counted as the same face at any overlap above zero, so a box clipping the edge of Immich's counted as a face found. At the 0.5 that COCO and WIDER FACE use, the figures in these notes and in `docs/known-differences.md` are lower and the average overlap is higher, because the near misses left the population instead of being averaged into it.
- **`scripts/ml-preflight.py` distinguishes "could not run" from "do not ship".** It fetches a face image, and doing that from inside the thread pool meant a slow link or a captive portal surfaced as failed inference and exit 1, which the gate defines as an mlx regression. The fetch now happens before the service starts and reports exit 2, which no longer resembles a crash.

- **`status` reported a running service as stopped outside US locales, and deleted its pidfile.** `ps` formats process start times through the caller's locale, and the writer (launchd, no `LANG`) and the reader (your terminal) are different processes: the same live process reads `Tue Aug 25` under `C` and `Tue 25 Aug` under `en_AU` or `en_GB`. The mismatch looked like PID reuse, so the pidfile was deleted, `stop` became a no-op that orphaned the service, and `start` collided on port 3003. Machine learning was the visible casualty because the worker has a fallback and it does not. By [@hiisukun](https://github.com/hiisukun) ([#169](https://github.com/epheterson/immich-apple-silicon/pull/169)).
- **A model pack that unzipped one directory deep re-downloaded 350MB on every prediction.** insightface extracts some packs to `models/<name>/<name>/`, where the loader cannot find them, so it deleted the pack and fetched it again, forever. `antelopev2` does this; `buffalo_l`, the default, does not. By [@uber1geek](https://github.com/uber1geek) ([immich-ml-metal#8](https://github.com/epheterson/immich-ml-metal/pull/8)).
- **Face detection missed faces Immich's own detector finds, and its confidence score was always 1.0.** The engine used Vision's landmarks request to do the detecting as well, which is a weaker detector and reports 1.000 for every face, so Immich's minimum-score setting had nothing to filter on. Detection now runs as a face-rectangles request and the landmarks pass runs on exactly those faces. Measured against Immich's own container on 24 images (48 reference faces, 7px to 125px), at Immich's own default settings, counting a face as found when the boxes overlap by at least 0.5 as COCO and WIDER FACE do: 23 of 48 faces are matched, up from 19. Of the faces 40px or larger, 11 of 13 are found, up from 10 of 13; faces between 20 and 40px went from 60% to 80%. Faces under 20px are all missed, which is Vision's floor. No false positives in either version: every detection overlaps a face Immich also found. Immich's `minScore` is deliberately not applied to Vision's confidences, which sit on a different scale from the ONNX detector it was tuned for; applying it dropped a quarter of what we detect.
- **The QuickLook thumbnail fallback ignored the size Immich asked for.** When ffmpeg cannot decode a file at all, the wrapper falls back to QuickLook; the resize argument was passed without its flag, so a preview requested at 1440 tall came back 1440 wide. Immich records that as a success, so the wrong size stayed until the asset was reprocessed. Measured on a 1920x1080 source: 1440x810 before, 2560x1440 after.
- **Settings and `status` now say when Homebrew is refusing to load the formula.** An untrusted tap makes `brew upgrade` and `brew outdated` do nothing and say nothing, which is indistinguishable from being up to date, so an install can sit on an old version indefinitely with no signal. Settings shows it under Software Update with a button that runs `brew trust`, and `status` prints the same command.
- **`ml-preflight.py` no longer carries a photograph.** It embedded a real image as base64, and the formula installs this tree wholesale, so v1.15.0 redistributed it with no source or licence recorded. The image is now fetched once and cached outside the repository. Raised by [@RxChi1d](https://github.com/RxChi1d) ([#167](https://github.com/epheterson/immich-apple-silicon/issues/167)).

- **On an x86 Homebrew, `watch` never noticed an upgrade.** It reads the installed VERSION through Homebrew's version independent `opt` symlink to tell that the code it is running has been replaced, and that path was written for `/opt/homebrew` only. Under an x86 brew at `/usr/local`, which is a real configuration on this machine under Rosetta, the read always failed and fell back to the version compiled into the running process, so it compared itself against itself and kept executing the old code until something restarted it.
- **On an x86 Homebrew, the menu bar app and the CLI disagreed about the install.** The app resolved Homebrew's location three separate times by two different rules. Two looked for the prefix holding the accelerator and one took the first `brew` binary that exists, so on a machine with both prefixes an accelerator under `/usr/local` was managed with the Apple Silicon brew, which has never heard of it. The version row came back blank, onboarding offered to install something already installed, and the CLI printed "Updates: blocked" while Settings showed nothing. There is now one answer that all three derive from, and it is decided by where the accelerator actually is.
- **The Swift mirror of the encoding settings was only half checked.** The test stopped at the default-off set, so which switches default off and the words the wrapper reads as on and off were pinned by nothing; emptying the set left the suite green while the pane would have shown hardware audio on by default. By [@RxChi1d](https://github.com/RxChi1d) ([#165](https://github.com/epheterson/immich-apple-silicon/pull/165)).

- **The Software position now names what it does not cover.** It is described as byte-for-byte identical to Docker, and the QuickLook fallback is not gated on any hardware switch, so a file ffmpeg cannot decode gets a thumbnail ffmpeg did not produce. Said in all four places the claim appears. Raised by [@RxChi1d](https://github.com/RxChi1d) ([#166](https://github.com/epheterson/immich-apple-silicon/issues/166)).

## 1.15.0 - 2026-08-22

### Added
- **One Processing pane in Settings**, replacing the Components, Machine Learning and Encoding panes. Each section shows only when the thing it configures is enabled.
- **Software and Hardware positions.** Software turns hardware decoding, video and audio off, which is what Immich's own container does, so video and thumbnails come out byte for byte what Docker produces, except for a file ffmpeg cannot decode at all, whose thumbnail comes from QuickLook. Hardware turns all three on. Any other combination reads as Custom.
- **Hardware audio encoding** with AudioToolbox (`aac_at`), about a third less CPU. On for new installs, off for upgrades, since it changes the bytes.
- **`immich-accelerator compare <video>`.** Encodes one of your files every way this Mac can and opens a page with the numbers and a frame from each.
- **`--preset` on `compare` and `encode-compare`**, for when your Immich is not on x264 `ultrafast`. On real footage `ultrafast` gives 66.6 MB at SSIM 0.967 where `veryfast` gives 33.2 MB at 0.972. Raised by [@RxChi1d](https://github.com/RxChi1d) ([#162](https://github.com/epheterson/immich-apple-silicon/issues/162)).

### Fixed
- `encode-compare` reported the last frame's SSIM as the mean, so a clip ending on black scored perfectly at every setting. By [@RxChi1d](https://github.com/RxChi1d) ([#160](https://github.com/epheterson/immich-apple-silicon/pull/160)).
- `encode-compare` reported the timings of the wrong setting. By [@RxChi1d](https://github.com/RxChi1d) ([#161](https://github.com/epheterson/immich-apple-silicon/pull/161)).
- HEVC lost its `hvc1` tag with hardware encoding off, which Apple's decoder rejects. By [@RxChi1d](https://github.com/RxChi1d) ([#159](https://github.com/epheterson/immich-apple-silicon/pull/159)).
- Re-running `setup` discarded your encoding settings.
- Settings changes did not reach a running accelerator, and applying one could start an accelerator you had stopped.

### Changed
- Encoder quality figures corrected for the SSIM bug above: software 0.967 and VideoToolbox 0.974, published in 1.14.0 as 0.961 and 0.980. Hardware still scores higher in about half the size; the gap is a third of what was printed.
- The mount switch describes both behaviours: SMB shares reconnect at login, and the accelerator watches the mount holding your library the whole time it runs.

## 1.14.0 - 2026-08-20

### Added
- **Encoding pane in Settings.** Hardware video encoding and hardware decoding, both on by default. The switches call `immich-accelerator encoding <switch> on|off`. Asked for by [@RxChi1d](https://github.com/RxChi1d) ([#155](https://github.com/epheterson/immich-apple-silicon/issues/155)).
- **Hardware decoding for thumbnails and previews.** Immich sends no `-c:v` for thumbnail jobs, so decode was tied to an encoder remap that never happened. About 25% less CPU and 31% less wall clock. 10-bit sources give `p010le` instead of `yuv420p10le` (55.3 dB PSNR); 8-bit output is byte-identical. By [@RxChi1d](https://github.com/RxChi1d) ([#153](https://github.com/epheterson/immich-apple-silicon/pull/153)).
- **Immich's CRF setting is translated to `-q:v`** for the VideoToolbox encoders, which ignore `-crf`. With CQ mode set to CQP it previously did the opposite of what it said. By [@RxChi1d](https://github.com/RxChi1d) ([#154](https://github.com/epheterson/immich-apple-silicon/pull/154)).
- **`immich-accelerator encode-compare <video>`** transcodes one file both ways and reports size, wall time, cpu time and SSIM, then names the VideoToolbox quality closest to the software result.
- **`IMMICH_ACCEL*` settings can be set in an `env` block in `config.json`.** On a Homebrew install there was no supported way to set them: the launch agent carries no environment, `launchctl setenv` does not reach it, and plist edits are undone on restart. A real environment variable still wins. Reported by [@RxChi1d](https://github.com/RxChi1d).

### Fixed
- **A wedged machine learning service held the port and never came back.** It had its own session, which excluded it from launchd's cleanup sweep, so any exit skipping the watcher's handler left it running. Reported, diagnosed and fixed by [@RxChi1d](https://github.com/RxChi1d) ([#157](https://github.com/epheterson/immich-apple-silicon/pull/157)).
- **A worker that ignored the first stop signal left its ffmpeg running,** still writing into the library. The escalation labelled every service as the dashboard, so the process-group ownership check refused. Introduced in 1.13.0.
- **A split install read its configuration out of an unrelated Docker container,** refused to start over a version mismatch that did not exist, and copied that container's database credentials into its own config. `immich_url` now decides. Reported by [@RxChi1d](https://github.com/RxChi1d) ([#139](https://github.com/epheterson/immich-apple-silicon/issues/139)).

### Changed
- **Encoder documentation corrected.** Immich asks for `preset ultrafast`, so software often finishes one file sooner. Measured on an M4 over 20 seconds of 1080p footage: software 12.5s cpu across about eight cores, hardware 5s across about two, SSIM 0.974 hardware against 0.967 software in half the size. The earlier figures came from a synthetic test pattern and were wrong.

## 1.13.0 - 2026-08-19

### Fixed
- **One packet could kill the machine learning service.** A request with an empty `Content-Length` header ended the process, with no authentication needed, and the service listens on every interface, so on a split deployment any host on the network could do it. Confirmed against 1.12.0 on a real install. Reported and fixed by [@RxChi1d](https://github.com/RxChi1d) ([#147](https://github.com/epheterson/immich-apple-silicon/pull/147)), along with a descriptor leak on abandoned connections that stopped the service accepting anything new, and ceilings on how much one connection can cost.
- **Stopping the worker left ffmpeg running.** When the worker's process id had been adopted rather than started here, only that one process was signalled, so a transcode kept running and writing into the library while the command reported the worker stopped. Restarting then queued the same asset again. Groundwork by [@RxChi1d](https://github.com/RxChi1d) ([#149](https://github.com/epheterson/immich-apple-silicon/pull/149)).
- **A second ML engine could be started on top of a healthy one.** Nothing asked whether the port was already held, so a lost pidfile produced a loop of failed starts. Reported with logs and fixed by [@RxChi1d](https://github.com/RxChi1d) ([#148](https://github.com/epheterson/immich-apple-silicon/pull/148)).
- **A library on an unresponsive network mount could freeze the accelerator.** Deciding whether a mount was present, or which process held a port, used calls that never return when a server has gone away rather than failing. The watcher froze at the moment its job was to notice, and could not restart anything. Both questions are now answered without touching the mount.
- **A failed native build no longer passes silently, or leaves a broken bundle behind.** `swift build` reports compile errors on standard output, which the build script discarded along with its progress lines, so a broken build printed nothing at all. It also built straight into the destination, so a failure left either a rejected bundle or the previous one sitting where something would run it. The build is staged now and promoted only once every check passes. Contributed by [@RxChi1d](https://github.com/RxChi1d) ([#151](https://github.com/epheterson/immich-apple-silicon/pull/151)).
- **A Docker installation whose daemon is not running no longer ends in a traceback**, and says why it fell back. Contributed by [@RxChi1d](https://github.com/RxChi1d) ([#145](https://github.com/epheterson/immich-apple-silicon/pull/145), [#146](https://github.com/epheterson/immich-apple-silicon/pull/146)).
- **The test suite no longer writes into the home directory of the machine it runs on**, so running it on a Mac that is serving a library is less disruptive. Not finished: it can still restart that machine's worker.

### Added
- **The worker waits instead of spinning when its database is gone.** On a split install Postgres and Redis usually live on the same box as the library, so when that box goes away the worker could do nothing but reconnect all night, filling its log, while `status` reported it running. It now stops after two minutes of silence, `status` names which service is missing, and it starts again by itself when they return. Machine learning keeps serving throughout. Verified against a real overnight outage.

## 1.12.0 - 2026-08-18

### Added
- **The native ML engine lets go of models it is not using.** Anything it loaded stayed in memory until the process exited, so a Mac that ran one Smart Search job held those weights all day, and `ViT-SO400M-16-SigLIP2-384__webli` alone is 2.3GB. Models now load on first use and are released after 300 seconds unused, the same default Immich's own container uses. `IMMICH_ACCEL_ML_MODEL_TTL` changes it, `0` keeps everything resident. A reload costs about two seconds. Contributed by [@RxChi1d](https://github.com/RxChi1d) ([#137](https://github.com/epheterson/immich-apple-silicon/pull/137)).
- **A benchmark across the whole SigLIP registry**, native against onnxruntime, on real photos rather than synthetic noise. Contributed by [@lesurJ](https://github.com/lesurJ) ([#143](https://github.com/epheterson/immich-apple-silicon/pull/143)).
- Issue templates, asking for the Mac, the versions, where the library lives, and the logs.
- `SECURITY.md` with a private disclosure route, and a CI badge.

### Fixed
- **A Docker install whose daemon is not running no longer crashes the accelerator.** `docker` commands were given timeouts, but a timeout raises something the callers were not catching, so instead of falling back to the API it ended in a traceback. Split deployments with Docker installed but stopped could not start. Contributed by [@RxChi1d](https://github.com/RxChi1d) ([#138](https://github.com/epheterson/immich-apple-silicon/pull/138)).
- `CONTRIBUTING.md` pointed ML contributors at the wrong repository. The native engine is here, in `native-ml/`. It also asked contributors to edit the changelog, which the release PR does, and now warns that the test suite can stop the worker on a Mac that is serving a library.
- **The test suite no longer writes into the home directory of the machine it runs on.** Around half of it never asked for the isolation fixture, so a run used the real `~/.immich-accelerator`: on a Mac serving a library it cleared the ML pidfile and took twenty minutes instead of twenty seconds. Not finished, a run can still restart that machine's worker, so `CONTRIBUTING.md` still says not to.
- The star history chart is commented out. GitHub restricted the stargazers API, so it renders as an error message for every repo, not just this one.

### Thanks
Code so far from [@lesurJ](https://github.com/lesurJ), [@pl4za](https://github.com/pl4za) and [@RxChi1d](https://github.com/RxChi1d). And for the bug reports that changed the code: [@shtefko](https://github.com/shtefko), [@jhoogeboom](https://github.com/jhoogeboom), [@flsabourin](https://github.com/flsabourin), [@Rustymage](https://github.com/Rustymage), [@KoenM9264](https://github.com/KoenM9264), [@goldhandconsultancy](https://github.com/goldhandconsultancy), [@xobust](https://github.com/xobust), [@exkuretrol](https://github.com/exkuretrol), [@pwnmeow](https://github.com/pwnmeow), [@Amoyblack](https://github.com/Amoyblack) and [@kg6kvq](https://github.com/kg6kvq). Every one of those is cited in a source comment somewhere in here.

## 1.11.1 - 2026-08-17

### Fixed
- **1.11.0 could stop the worker on a perfectly healthy machine.** Its new library check decided the library was gone whenever it could not read the marker file on it. On macOS a background service reading a network volume can block until that read times out, with no prompt anyone is there to answer, so a mounted and healthy NAS library looked exactly like one that had been unplugged. Whether the mount is present is now read from the mount table, which is kernel state: it cannot hang, cannot be denied, and answers only the question being asked. A read that fails is reported, with its reason, and never stops the worker.
- **A hung network mount could wedge the accelerator completely.** The startup checks tested the library path with `os.access` in the watcher's own process. On a mount whose server has stopped responding that call never returns, and it was made while holding the start lock, so the watcher froze and every later start blocked behind it: the service could not be recovered without killing the process. Seen for real when a NAS stopped serving NFS while still answering ping and HTTP. Every check that touches the library path now runs in a child process with a timeout, and the periodic check reads the mount table instead, which never touches the filesystem at all.
- **A NAS library could refuse to start the worker indefinitely, with no usable explanation.** The startup check refused whenever it could not verify the marker, including when it merely timed out, and printed the same four lines whatever the cause. It now says what actually went wrong, and proceeds when the mount is present: the check exists to stop the worker writing into a local placeholder that a later mount would hide, and a mounted path is not a placeholder. The release Mac had logged this 1833 times.

## 1.11.0 - 2026-08-17

### Fixed
- **A library on a network mount that goes away no longer shreds the queue.** macOS drops SMB and NFS mounts on sleep, on network churn, and when a NAS reboots. Immich stores absolute paths, so every job then failed instantly on ENOENT: nothing crashed, jobs drained into failures, and no log line named the cause. The worker is now paused while the library is unreachable and starts again by itself when it returns. A single slow probe is not enough to stop it: a busy NAS and a missing one look the same to one check, so the library has to stay unreachable for two minutes first, while a remount is attempted immediately. Diagnosed on real hardware by [@pl4za](https://github.com/pl4za) ([#130](https://github.com/epheterson/immich-apple-silicon/pull/130)).
- **The accelerator puts the mount back on its own.** While the library is healthy it records how the mount is put together, then replays that if the mount drops, at the exact path Immich has in its database rather than wherever Finder would land it. Works for SMB and NFS, and needs no menu bar app. Attempts back off, and stop if the server rejects the credentials rather than retrying a known-bad password into an account lockout.
- **`status` says why a worker is down.** A worker held down for a missing library used to look exactly like one the user turned off, which invites starting it by hand into the same failure.
- **An ML service that loses its pidfile is taken back instead of disowned.** A pidfile can go missing while the process it names is perfectly healthy, and the watcher then treated its own engine as somebody else's service and left it alone: `status` and the menu bar said ML was stopped while it was serving every request, and nothing would have restarted it if it had wedged. Found on the release Mac running that way for four days. Docker's own ML container is still left alone, as before.
- **A wedged ML service no longer downgrades the engine when it restarts.** Killing it and starting the replacement in the same breath raced the socket release; since 1.10.0 the native engine exits rather than lingering when it cannot bind, so losing that race meant falling back to the Python venv and running on the slow engine until someone noticed. Both restart paths now wait for the port to actually be free.
- **Jobs retry until they can actually succeed.** A NAS that is unreachable for a week is not a reason to give up on a photo. Retries stay unlimited, with the delay between them now rising to an hour instead of five minutes so a long outage costs a handful of attempts rather than thousands. Contributed by [@pl4za](https://github.com/pl4za) ([#129](https://github.com/epheterson/immich-apple-silicon/pull/129)).
- **The dashboard no longer reports a queue as done while it is still working.** Contributed by [@pl4za](https://github.com/pl4za) ([#131](https://github.com/epheterson/immich-apple-silicon/pull/131)).
- **The HEIC/RAW decode shim handles `clone()` and stream use.** A pipeline forked into two outputs had both branches recorded on one list, so each output silently received the other's operations. Immich 3.0.2 does not do this on the HEIC path, so no thumbnail shipped wrong, but the shim wraps whatever Immich the user is running.

### Added
- **Mount NAS shares at login**, a Settings switch that remembers the SMB shares mounted when you turn it on and reconnects any that are missing. Contributed by [@pl4za](https://github.com/pl4za) ([#130](https://github.com/epheterson/immich-apple-silicon/pull/130)).

### Changed
- **The README is a table of contents instead of a wall.** Usage, deployment, the ML engine, known differences, troubleshooting and security are separate documents now, with a repo layout tree and a guide to the scripts. Contributed by [@lesurJ](https://github.com/lesurJ) ([#128](https://github.com/epheterson/immich-apple-silicon/pull/128)).
- **Fewer test failures for contributors who develop on a working install.** Tests scanned the machine for live worker processes and made real HTTP calls to a running ML service, so a contributor saw failures that had nothing to do with their change ([#132](https://github.com/epheterson/immich-apple-silicon/pull/132)). This is not finished: tests that do not ask for the temporary-data fixture still use the real `~/.immich-accelerator`, so running the suite on a Mac serving a library can still disturb it.

## 1.10.0 - 2026-08-10

### Added
- **The whole SigLIP and SigLIP2 family now runs on the native MLX path instead of onnxruntime.** All 17 model and resolution combinations in Immich's zoo, where before only the default ViT-B-32 had a fast path. Measured on an M4: 2x-5x faster CLIP image embeddings, with the bigger models seeing the bigger win, since a fixed CPU-side resize cost dominates less when there is more GPU work to amortise it against. Embeddings were checked against Immich's own ONNX export on real library previews and agree to better than 0.999 cosine, so existing search indexes stay valid. Contributed by [@lesurJ](https://github.com/lesurJ) ([#123](https://github.com/epheterson/immich-apple-silicon/pull/123)).
  - First use of one of these models downloads its weights from the model's own Hugging Face repository, several gigabytes for the larger scales, separate from Immich's ONNX export. The menu bar shows the progress; a model that is already downloaded starts instantly.

### Fixed
- **26 of the 54 CLIP models were fed the wrong pixels.** Immich's own preprocessing config says how an image should be fitted to the model's input: most CLIP models want the short side scaled and the middle cropped, but the entire SigLIP and SigLIP2 family, plus the two `dfn5b` ViT-H-14 models, want the image squashed to a square with nothing cropped away. The accelerator always cropped. The visual tower therefore saw a centre crop of every photo while the text tower was unaffected, which quietly degrades how well a search phrase matches its picture. Found and fixed by [@lesurJ](https://github.com/lesurJ) ([#122](https://github.com/epheterson/immich-apple-silicon/pull/122)).
  - **If you use a SigLIP, SigLIP2 or dfn5b model, re-run Smart Search** (Administration → Jobs → Smart Search → All) once you are on this version. Embeddings created before it were built from the wrong crop, and a half-corrected index is worse than either.
- **The ML service could lose its port and never say so.** If something was already listening on port 3003, the service carried on running and answering nothing, because a bind failure is reported asynchronously and nothing was watching for it. Every restart after that leaked another idle process and left `ml.pid` naming one that served no traffic, so `immich-accelerator restart` would dutifully kill the wrong process and change nothing. Found on the release Mac with six such processes accumulated over four days. It now exits with the reason on the first failure.
- **A running-but-unresponsive ML service is now restarted.** The watcher treated a live PID as a working service, so anything that left the process up but not serving went unnoticed indefinitely. It now checks that the service actually answers, with a long grace period so a cold start or a multi-gigabyte first-use model download is never mistaken for a hang.
- **HEIC/RAW thumbnails could fail permanently on a NAS-backed library.** The decode shim ran the decoder synchronously, blocking the worker's event loop, and with it BullMQ's lock-renewal timer, for the whole decode. On a NAS over SMB a legitimate decode takes 20 seconds or more, which was long enough for the lock to lapse and the job to be retried forever. The decoder now runs async, so a slow decode no longer blocks anything, and decode concurrency is capped at 1 by default (`IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY` to raise it) since this NAS measurably slows down under concurrent reads.
- **Some videos never got a thumbnail.** ffmpeg's HEVC decoder can hard-reject a stream (real HDR10/BT.2020 phone footage) that macOS's native AVFoundation decodes fine. Confirmed not jellyfin-ffmpeg-specific: a stock Homebrew ffmpeg build fails identically. The ffmpeg wrapper now falls back to QuickLook for a single-frame thumbnail extraction that fails this way; never fires for a full video transcode.
- **`logs ml` streams as it happens** instead of sitting blank and then dumping a stale chunk. stdout is block-buffered once it is redirected to a file, under both the native and Python engines. The native engine also logs a line per request now, which the Python engine always got for free from uvicorn. Contributed by [@lesurJ](https://github.com/lesurJ) ([#121](https://github.com/epheterson/immich-apple-silicon/pull/121)).
- **Interrupted model downloads no longer strand gigabytes on disk.** The parallel fetch preallocates the whole file before writing, so an interrupted download left something reporting its full multi-gigabyte size under a name that nothing would ever clean up, and every retry added another. Stale partials are now removed before a fetch starts.
- **A model download that returns the wrong bytes is now detected.** Each chunk was accepted on its HTTP status alone, so a short or misaligned response could be written into the file, published as a complete checkpoint, and cached that way permanently. Chunk lengths are checked against what was asked for.
- **Model downloads are visible and much faster.** The native path's fetch never reported progress, so the single longest wait the service has looked like nothing was happening; it now shows in the menu bar like the ONNX one. The fetch was also effectively single-threaded despite splitting the file into eight parts, and native models were downloading ONNX weights they would never open. A 3.3GB checkpoint now lands in under a minute, and one model's cache went from 1.2GB to 33MB.

### Changed
- **CI compiles the native ML engine on every pull request.** It never did: the Swift half of the project was only built at release time, so a change could pass every check and still not compile.

## 1.9.0 - 2026-08-07

### Added
- **Turn the worker, ML, or dashboard off independently.** 1.8.0 made the dashboard optional; that is now one rule instead of a special case. `immich-accelerator component ml off` leaves the Mac doing thumbnails, video and metadata while an existing box keeps doing ML, which was not possible before. `component worker off` is the reverse, an ML-only compute node. `component` with no arguments lists what's on. Changes apply immediately, including to a running service, and the menu bar app's Settings window has the same three switches. Every existing install keeps all three on.
  - Toggling ML restarts the worker. The ML URL is fixed in the worker's environment when it starts, so without a restart the worker would keep talking to an engine that is no longer there.
  - With ML off and no `"ml_url"` set, Immich's own Machine Learning URL applies. Its default is a Docker-internal hostname a native worker cannot resolve, so the accelerator now says so at startup rather than letting every ML job fail quietly.
- **`setup --ml-only`: run a spare Mac as a network ML node.** No worker, no Docker, no Postgres, no Redis, no library mount, just the ML engine reachable at this Mac's IP for another Immich instance's Remote Machine Learning URL. Contributed by [@lesurJ](https://github.com/lesurJ) ([#119](https://github.com/epheterson/immich-apple-silicon/pull/119)).
- **`IMMICH_ACCEL_ML_THREADS` caps ML CPU use.** The ONNX models in the CLIP zoo now use every core (see below), which is right on an idle Mac and less obviously right while the worker is transcoding on the same machine. Set it to a number to cap ML without touching the worker; unset keeps the default. The cap is nearly free because the parallelism saturates early: on an M4 with ViT-B-16, capping to 2 measured 179ms against 175ms uncapped, for 8 fewer threads competing with the worker.

### Changed
- **CLIP models in the model zoo are roughly twice as fast.** onnxruntime was pinned to a single thread, set when the engine only ran face recognition and never revisited when the model zoo landed in 1.7.0. Measured on an M4: ViT-B-16 347ms to 181ms, ViT-B-16-SigLIP 357ms to 163ms, with byte-identical embeddings, so existing search indexes are unaffected. Found and fixed by [@lesurJ](https://github.com/lesurJ) ([#118](https://github.com/epheterson/immich-apple-silicon/pull/118)).
- **Menu bar: per-queue progress.** Thumbnails, Search, Faces, Text and Video each get a progress bar and a remaining count instead of one aggregate "N processing". Only queues with work left are shown. This reads the accelerator's own dashboard API, so it appears when the dashboard is enabled and the panel simply omits it when not; the menu bar still works with the dashboard switched off. The idea comes from [Immich-Accelerator-Helper](https://github.com/pl4za/Immich-Accelerator-Helper) by [@pl4za](https://github.com/pl4za), which surfaced this data before we did.
- **Menu bar: a component you turn off disappears rather than showing red.** The status icon also stops judging components you turned off, so an ML-only Mac no longer sits amber forever for missing a worker it was told not to run.
- **`status` distinguishes "disabled" from "stopped".**
- **Settings is now a sidebar window** (General, Components, Machine Learning, Diagnostics) instead of one long column of hand-built rows. Controls line up because macOS lays them out rather than the app hand-placing them, no pane is a long scroll, and the ML self-test has a button instead of being reachable only by knowing you could click the ML row in the menu.
- **The dashboard shows Face Detection and Text (OCR) as separate bars.** They were merged into one "Face Detection · OCR" bar, which could not be accurate: faces is counted over assets that have previews and OCR over every live asset, so one bar always misreported at least one of them. Both views now show the same five queues.

### Fixed
- **The dashboard reported 100% complete while assets were still unprocessed.** Whenever Immich's queues were empty, every progress bar jumped to 100% and the remainder was labelled "skipped", on the assumption that anything left after a drained queue must be unprocessable. That is true for a handful of corrupt files and badly wrong for a library that simply has not been queued yet: a 174,000-asset library with 106,000 assets awaiting embeddings showed four full bars and reported the work done. Percentages are now always done over total, and the remainder is reported as "not queued", which is what it is. This is also why the dashboard and the menu bar used to disagree.
- **Menu bar: the panel no longer resizes while you are reading it.** The progress rows came from a call with a 2 second timeout, and any slower reply blanked all five rows until the next poll, so the panel shrank and regrew every few seconds on a large library. A slow reply now keeps the last known values, and which rows exist is decided when you open the panel rather than changing under the pointer.
- **Menu bar: no more querying your Immich database in the background.** Fetching per-queue progress runs a full aggregate over the asset table, measured at about 1.5 seconds on a 174,000-asset library. It was running every 15 seconds for as long as the app was open, to compute rows nobody was looking at. It now runs only while the panel is open, so the app costs an idle Mac nothing.
- **The Settings window always opens fully on screen**, and the checklist no longer prints the app and background-service versions as two rows when they are the same number.

## 1.8.0 - 2026-08-05

### Added
- **The web dashboard is now optional.** It used to start with every `start` and `watch`, and the only way to not have it was a port collision. Set `"dashboard": false` in `~/.immich-accelerator/config.json`, or run `immich-accelerator dashboard off`, and it stays down; `dashboard on` brings it back. The worker and ML service are unaffected either way, so the CLI, the dashboard, and the menu-bar app are now independent choices. Existing installs keep the dashboard on.
- **Menu-bar app: a Configuration section that validates your setup.** Each item (config file, core version, ML engine, Immich reachability, API key, dashboard, data directory) shows its real path and whether it is actually working, including when the native engine has fallen back to Python. A "Copy for issue report" button puts the same checklist, versions, and recent log lines on the clipboard for pasting into a GitHub issue. The API key is never included, only whether it validated.
- **Menu-bar app: a dashboard switch and a Software Update section**, showing the menu-bar and core versions side by side.
- **Model downloads are visible.** Switching to one of the large CLIP models pulls several gigabytes on first use, and until now nothing said so: search jobs simply failed and retried while it ran. The menu bar now shows "Downloading model…" with progress, Settings explains that search jobs retry until it completes, and the fetch retries on a dropped connection instead of failing the whole model.

### Fixed
- **Large CLIP models could not be used with the native engine** (#116). Models too big for a single file store their weights separately, and the accelerator only downloaded the model definition, so the tower failed to load with no obvious error. Three models were affected: `ViT-SO400M-16-SigLIP2-384__webli`, `ViT-H-14-378-quickgelu__dfn5b`, and `XLM-Roberta-Large-ViT-H-14__frozen_laion5b_s13b_b90k`. All three were verified loading and embedding on Apple Silicon for this release; smaller models were never affected, which is why this went unnoticed in 1.7.0. Expect a multi-gigabyte download the first time Immich requests one of them. Reported by [@lesurJ](https://github.com/lesurJ).
- **`ml-test` no longer implies your CLIP model setting was ignored.** It probes with a fixed `ViT-B-32__openai`, which looked like the configured model had not taken effect. It now also prints the model Immich is actually configured to use, and notes that the check does not reflect it. Reported by [@lesurJ](https://github.com/lesurJ).
- **Refuse to start when a media folder points at a disk that isn't mounted** (#115). Putting `thumbs/` or `encoded-video/` on a fast SSD via a symlink is supported, but if that disk was not mounted the accelerator started anyway and every job writing there failed. It now names the broken path and stops. The README documents the symlink setup. Raised by [@xobust](https://github.com/xobust).
- **Menu bar: the Dashboard row is hidden when the dashboard is turned off**, instead of showing a permanent "Not running".

### Changed
- **Updating the menu-bar app now updates the whole accelerator.** Sparkle only replaces the app itself, so an app updated that way could sit on top of an older core. The app now brings the core up to its own version on launch, keeping the two in lockstep however you update.

## 1.7.2 - 2026-07-18

### Added
- **Menu-bar app updates itself (Sparkle).** The menu-bar app now checks for and installs its own updates in the background, with a "Check for Updates…" item in the panel for an on-demand check. Updates are EdDSA-signed and verified against a public key built into the app, so it only installs a build signed with the matching private key. `brew upgrade` continues to update the menu-bar app as well; both track the same release, so they stay in sync.

### Fixed
- **Menu-bar panel dismisses on click.** Clicking an action in the panel (Open Immich / Dashboard / Logs, Settings, Check for Updates) now closes the panel like a normal menu instead of leaving it floating, and a separator groups the "Open" actions.

### Changed
- **Menu-bar app is now Developer ID signed and notarized, and installs to `~/Applications`.** Earlier builds were ad-hoc signed, so the cask stripped macOS quarantine in a `postflight` to open on a fresh machine. The app is now signed and notarized by Apple, so it launches cleanly with no workaround. It installs to `~/Applications` (user-writable), so Sparkle can replace it in place without an admin prompt. `brew` stays the source of truth for the installed version and `brew upgrade` keeps the app current; Sparkle and `brew` track the same release and converge. The core formula was never affected; Homebrew does not quarantine formula bottles.

## 1.7.1 - 2026-07-18

### Fixed
- **Native ML now actually runs natively on a fresh install** (#111). The native ML binary's bundled `onnxruntime` linked its own dependencies (`onnx`, `protobuf`, `re2`, and ~80 `abseil` libraries) by absolute Homebrew paths. Those are only present on a machine that already has those formulae installed (like the CI build runner), so on a normal install the libraries were missing, the native binary crashed at startup with `dyld: Library not loaded: …/libonnx.dylib`, and the accelerator silently fell back to the Python engine (the menu bar showed PYTHON regardless of the `ml_engine` setting). The release bundle is now fully self-contained: every non-system dependency is vendored beside the binary with relocatable `@loader_path` paths, and the build now fails if anything still references the Homebrew prefix, so this cannot silently ship again. Reported by [@shtefko](https://github.com/shtefko).
- **Menu-bar cask no longer Gatekeeper-blocks on first launch.** The app is ad-hoc signed (no Developer ID / notarization), and Homebrew quarantines cask downloads, so a fresh `brew install --cask …-menubar` would fail to open on a machine that had never seen the app ("cannot be opened, unidentified developer"). The cask now strips the quarantine flag in a `postflight` step so it launches cleanly. (The core formula was never affected, Homebrew does not quarantine formula bottles.)
- **Menu-bar cask no longer prints a deprecation warning** on every `brew update` / `brew upgrade` (#112). Switched `depends_on macos: ">= :sonoma"` to the current symbol form `depends_on macos: :sonoma` (same meaning, macOS Sonoma or newer). Reported by [@shtefko](https://github.com/shtefko).

## 1.7.0 - 2026-07-17

### Added
- **Full CLIP model-zoo support in the native ML engine.** The native Swift engine is no longer limited to the default ViT-B-32: any CLIP model selectable in Immich (ViT-B-16, ViT-L-14, LAION variants, the SigLIP family, and anything else Immich publishes) now runs natively. The engine downloads Immich's own ONNX exports on first use (the same files the Docker ML service uses, cached in `~/.cache/immich-ml-native/zoo`) and runs them through onnxruntime with Immich's exact preprocessing and tokenization (including SigLIP's sentencepiece tokenizer and text canonicalization), so embeddings match the Docker service (textual cosine 1.0, visual ~0.9996 in validation against Immich's own pipeline). The default ViT-B-32 keeps the existing bit-identical mlx fast path. Model switching follows the Python service's semantics; unknown or unsupported models return a clear error instead of a wrong embedding. Architecture insight (running Immich's ONNX zoo natively) credit: [michina-swift](https://github.com/lucka-me/michina-swift) by [@lucka-me](https://github.com/lucka-me).
- **Menu-bar app.** A native SwiftUI menu-bar app for the accelerator. A traffic-light bolt shows health at a glance (green idle, amber while the worker is processing, dim when stopped), and the panel breaks out worker / ML / dashboard status with a NATIVE or PYTHON engine badge and a live job count (from Immich's `/api/jobs`). It can start / stop / restart the services, run `ml-test` inline, and open Immich, the dashboard, or logs. A first-run flow guides a fresh install through Homebrew install and setup, and a settings window shows how the accelerator is wired, switches the ML engine (native/python), and reveals the API key. It reads the accelerator's own state (pidfiles, the ML service's `/ping`, config) with no extra daemons, and ships as a small ad-hoc-signed app: `brew install --cask epheterson/immich-accelerator/immich-accelerator-menubar`. Design inspired by [Immich-Accelerator-Helper](https://github.com/pl4za/Immich-Accelerator-Helper) by [@pl4za](https://github.com/pl4za).

### Changed
- **Old Immich server builds are pruned automatically.** Each extracted Immich server (`~/.immich-accelerator/server/<version>`) is roughly half a gigabyte, and until now none were ever removed, so a long-running install accumulated every version it had run. The accelerator now keeps only the current build (build data is shared and stamped for a single version, so an older build can't be served from cache anyway and is dead weight) and prunes the rest, including any leftover `.staging` dirs, once the worker is up on the new version.

### Fixed
- **Dashboard no longer gets confused with another service on its port.** `start_dashboard` used to adopt whatever process was listening on the dashboard port, so on a machine where something else holds it (e.g. a container proxy like OrbStack on 8420) the accelerator adopted that process and never started its own dashboard. It now verifies a port-holder is actually our dashboard before adopting, and the port is configurable via `"dashboard_port"` in `~/.immich-accelerator/config.json` (default 8420) to dodge a collision.
- **Release workflow could not upload the native ML bundle** (HTTP 403): the build job now requests `contents: write`, so release assets attach without manual intervention. The v1.6.0 assets were uploaded by hand; installs were unaffected.
- **Menu bar "Open Immich" now uses your public domain.** It prefers the external domain configured in Immich's server settings and falls back to the local address the worker connects to, instead of always opening the internal IP.
- **Zoo engine hardening** (from a multi-agent code review): eager-loaded ONNX sessions to fix a Swift exclusive-access crash under concurrent `/predict` requests, strict validation of zoo model names (blocks path-traversal / URL injection from the model string), EOT-token preservation on prompt truncation, and attention-mask support for multilingual (2-input) textual towers.

## 1.6.0 - 2026-07-16

### Added
- **Native Swift ML engine, the new default (with automatic Python-venv fallback).** The ML service (CLIP visual and text, face detection and recognition, OCR) can now run as a single native Swift binary instead of the ~1.5 GB Python venv (torch, mlx, onnxruntime, opencv, insightface) and the mlx-pin crash surface that came with it (#38, #103). CLIP runs on `mlx-swift` with the same mlx-community weights; face embedding runs the identical InsightFace ArcFace model through onnxruntime's C API; detection and OCR use Apple's Vision framework. Same models and weights, so embeddings stay in the same space as an existing Immich index and face clusters: no re-index, no re-cluster. Validated against the Python service on real library photos (CLIP visual cosine ~0.996, CLIP text 1.0, face embedding ~0.999 bbox-matched, OCR identical). The native engine is preferred automatically; if its bundle or models are missing, or it fails to start or become healthy, the accelerator falls back to the Python venv so ML is never left down. On a fresh install the models (~740MB) download once in the background on first native start, so ML runs on the Python engine for a few minutes until they arrive. **To switch back to the Python engine**, set `"ml_engine": "python"` in `~/.immich-accelerator/config.json` and restart the accelerator (`brew services restart epheterson/immich-accelerator/immich-accelerator`); set it back to `"native"` or remove the key to return. Distributed as an ad-hoc-signed relocatable bundle over Homebrew, so there is no notarization step and no Gatekeeper friction.

## 1.5.32 - 2026-07-15

### Fixed
- **Install could silently ship a broken ML venv** (#17, #105): the dashboard (`uvicorn`) and the ML service (`fastapi`) both run out of one venv built in the formula's `post_install`. If that `pip install` partially failed (typically a flaky connection on the large `torch` download that `mlx_clip` pulls in), the venv existed but was missing packages, and nothing caught it, so the CLI reported the new version while the dashboard and ML crashed at runtime with `ModuleNotFoundError: No module named 'uvicorn'` / `'fastapi'`. The formula now (1) retries the dependency install a couple of times so a transient network blip self-recovers, and (2) verifies `fastapi`, `uvicorn`, `mlx`, and the dashboard app actually import after install, failing the install loudly (pointing at `brew reinstall immich-accelerator`) instead of shipping a half-working setup. If you hit this on 1.5.31, `brew reinstall immich-accelerator` rebuilds the venv. Reported by [@jhoogeboom](https://github.com/jhoogeboom) and [@yz47](https://github.com/yz47).

## 1.5.31 - 2026-07-15

### Fixed
- **Reverted the mlx pin lift: mlx 0.32.0 also crashes CLIP** (#103). v1.5.29 lifted `mlx>=0.22.0,<0.31.2` to allow 0.32.0 after a re-test that only exercised `mlx_clip.image_encoder` directly. That was insufficient: the real ML service `/predict` path hard-crashes under 0.32.0 with `std::runtime_error: There is no Stream(cpu, 1) in current thread` (the CPU-stream analogue of 0.31.2's #38 gpu-stream crash), on multiple Macs. The pin is back to `mlx>=0.22.0,<0.31.2` (resolves to 0.31.1, the last known-good). Run `brew upgrade immich-accelerator`; if you were on 1.5.29/1.5.30 with ML failing, this restores it. Reported by [@shtefko](https://github.com/shtefko).

### Added
- **`scripts/ml-preflight.py`, a real-model gate for mlx/ML changes.** It boots the actual ML service with `STUB_MODE=false` and hammers `/predict` with concurrent real CLIP inference, detecting the SIGABRT that a `STUB_MODE` test or an `image_encoder`-only loop misses. Verified it fails on mlx 0.32.0 (captures the `Stream(cpu, 1)` abort) and passes on 0.31.1. The mlx pin and the `ml` submodule are now gated on this on Apple Silicon (see CLAUDE.md), and the weekly mlx-pin check points re-tests at it. This is the gap that let the v1.5.29 regression ship.

## 1.5.30 - 2026-07-14

### Fixed
- **Camera RAW thumbnails failed** (#99): Canon CR2 (and other camera RAW such as Nikon NEF, Sony ARW, Adobe DNG, Fujifilm RAF) died in `AssetGenerateThumbnails` with `tiff2vips: Old-style JPEG compression support is not configured`. Sharp's prebuilt libvips on macOS lacks old-style-JPEG support and has no dcraw/libraw loader, so it cannot read a RAW file's embedded image. The HEIC decode shim now also detects RAW by extension and pre-decodes it via Homebrew `vips` (fuller libtiff/libjpeg for TIFF-based RAW like CR2/NEF/ARW/DNG, plus libraw for the rest), the same libvips Docker Immich uses, before handing the result to Sharp. Works headless; OCR and face are untouched (RAW decode affects thumbnail generation only). Verified on an M4 Mac Mini with a real Canon CR2: bundled Sharp alone fails with the tiff2vips error, and with the shim it produces a valid thumbnail. Closes another macOS-only decode gap after the HEIC fix (v1.5.28). Reported by [@shtefko](https://github.com/shtefko).
- **Headless HEIC decode was silently falling back to `sips`**: Sharp's prebuilt libvips exports a bogus `VIPSHOME` (the GitHub-runner path it was built in, e.g. `/Users/runner/work/sharp-libvips/...`) into the process environment when it loads. The decode shim spawned the Homebrew `vips` with that inherited `VIPSHOME`, so `vips` looked for its loader modules (libheif for HEIC, the RAW loaders) in a nonexistent directory and failed with `VipsForeignLoad: ... is not a known file format`, falling back to Apple's `sips`. Because `sips` needs a logged-in GUI session, on a headless Mac the primary `vips` path (the entire point of the v1.5.28 HEIC fix) never actually ran, so HEIC thumbnails quietly depended on a desktop session. The shim now drops a `VIPSHOME` that points at a nonexistent directory before spawning a decoder, so `vips` uses its own compiled-in module path and decodes HEIC and RAW headless as intended; an intentional, existing `VIPSHOME` is preserved. Surfaced while adding RAW support and verified on a headless M4 Mac Mini (HEIC now decodes via `vips`, not `sips`).

### Performance
- The `vips` decode intermediate is now written as a lossless deflate-compressed TIFF (roughly 40% smaller than uncompressed) to trim peak memory and temp I/O when decoding large RAW frames. Pixels are unchanged; Sharp reads the deflate TIFF the same way.

## 1.5.29 - 2026-07-14

### Changed
- **Lifted the mlx pin now that 0.31.2's CLIP crash is fixed** (#38): the bundled `immich-ml-metal` fork pinned `mlx>=0.22.0,<0.31.2` because mlx 0.31.2 hard-crashed CLIP inference in the worker's thread pool (`std::runtime_error: There is no Stream(gpu, 0) in current thread`, SIGABRT). mlx 0.32.0 is verified to fix it: 1,800 concurrent CLIP inferences from a 4/8-worker `ThreadPoolExecutor` against real `clip-vit-base-patch32` weights on Apple Silicon, zero aborts. The pin is now `mlx>=0.22.0,!=0.31.2,<0.33.0`, which excludes only the known-bad 0.31.2, allows the verified 0.32.x (currently the sole in-range build), and caps below the untested 0.33 minor. The weekly mlx-pin check now tracks that 0.33.0 ceiling instead of 0.31.2, so it stops nagging about 0.32.0. Blast radius is CLIP only: OCR runs on Apple Vision, face on onnxruntime, neither imports mlx.

## 1.5.28 — 2026-07-12

### Fixed
- **HEIC thumbnails failed on headless Macs** (`Input file contains unsupported image format` on `AssetGenerateThumbnails`): the HEIC decode shim transcoded via Apple's `sips`, but `sips` needs a logged-in GUI (Aqua/WindowServer) session, so in a headless launchd service it silently produced empty output and no HEIC thumbnail was generated. The shim now decodes via libheif (`vips`, already a dependency, then `heif-convert`) as the primary path, which works with no GUI session and matches Docker Immich's own libvips+libde265 output; `sips` remains a last-resort fallback for a logged-in desktop. Each decoder's output is validated before use, and the shim logs which decoders it resolved at startup.

## 1.5.27 — 2026-07-09

### Fixed
- **Immich 3.0 core plugin failed to import** (`Failed to import plugin from /build/plugins/immich-plugin-core`): the v1.5.24 layer-download early-exit treated `plugins/<name>/dist/plugin.wasm` as "plugin complete", but 3.0 ships the plugin's `manifest.json` (at the plugin root) in a separate image layer. Extraction stopped after the wasm layer and dropped the manifest, so the worker could not import the plugin and workflow features were unavailable. The fix has two parts: `_build_has_core_plugin` now requires BOTH the manifest and the wasm before the early-exit fires; and the cached-server check now verifies the plugin actually belongs to the version being served before trusting the cache, so a broken 3.0 install self-heals on the next start after upgrading. Because `build-data` is a single shared directory that only reflects the last-extracted version, that check is keyed on a version stamp written to `build-data` once it is complete, which avoids both trusting a stale cross-version plugin and needlessly re-downloading a cache that is fine. Existing installs (whose complete `build-data` predates the stamp) and offline `--import-server` users are adopted in place rather than re-downloaded, by matching the plugin against the requested version's layout, so upgrading is free. Applies to the ghcr download, local-Docker extraction, and offline import paths. Found by dogfooding 3.0.

## 1.5.26 — 2026-07-09

### Fixed
- **Motion-photo / video metadata errors on Immich 3.0** (#95): `probePackets` failed with `TypeError: Cannot read properties of undefined (reading 'split')`. The pg_dump shim wraps `child_process.execFile` but dropped its `util.promisify.custom` symbol, so Immich 3.0's `const execFile = promisify(execFileCb)` fell back to the default promisifier and resolved to a bare stdout string instead of `{ stdout, stderr }`; destructuring `{ stdout }` then yielded `undefined`. The shim now reinstalls a custom promisifier so `promisify(execFile)` keeps the `{ stdout, stderr }` contract. A 3.0-only codepath, latent until now. Reported by [@shtefko](https://github.com/shtefko).

## 1.5.25 — 2026-07-05

### Fixed
- **Worker crash from file-descriptor exhaustion** (#89): Immich leaks file handles while processing some media (a reporter hit it on Sony A7IV XAVC files on an external drive), opening each source file and never closing it. His diagnostic (from v1.5.23) showed ~49,000 open descriptors, all pointing at the source files; once the fd table is that large macOS fails `spawn()` with `EBADF` and the worker crashes. The watcher now monitors the worker's live open-fd count (summed across worker processes, via libproc) and restarts the worker before the table gets dangerous (default 10,000; a healthy worker sits around 150), with a cooldown to avoid thrash. Tunable via `IMMICH_ACCEL_FD_RESTART_THRESHOLD` (0 disables) and `IMMICH_ACCEL_FD_RESTART_COOLDOWN`. This is a safety net for an upstream Immich leak, not a fix for the leak itself.

## 1.5.24 — 2026-07-03

### Immich 3.0 support
- **Plugin-path detection** now recognizes both the 2.7 layout (`corePlugin/`) and the 3.0 layout (`plugins/immich-plugin-core/`). Immich 3.0 renamed the WASM core-plugin directory, which made the layer-download early-exit never fire on 3.0, so setup downloaded every image layer instead of stopping once the small plugin layer arrived. Setup is fast again on 3.0. The rest of the 3.0 worker (extraction, native Sharp, ffmpeg wrapper, plugin load, worker start) was verified end to end.
- README notes the worker tracks your Immich version, verified with 2.7.x and 3.0.x.

Note: moving your own Docker stack from 2.7 to 3.0 requires Immich's database migration (pgvecto-rs to VectorChord); that is on the Immich side, not the accelerator.

## 1.5.23 — 2026-07-03

### Diagnostics
- **`spawn EBADF` instrumentation** (#89): when a child-process spawn throws (the crash a reporter hits during ffmpeg capability detection, not reproducible on any environment we can build), the shim now logs the file-descriptor state at the point of failure, which of fd 0/1/2 is invalid, the requested stdio, and the process's open fds, then re-throws unchanged. Fires only on the error path; silent in normal operation. This is to capture the root cause on the affected machine.

## 1.5.22 — 2026-07-02

### Fixed
- **pg_dump shim wrapped `child_process` spawn twice** (#89): the shim called `install()` for both `child_process` and `node:child_process`, which are the same object on modern Node, so every spawn ran through two nested wrappers (two `pg_dump_shim.js` frames in stack traces). Now guarded to patch a given module object once. This is hardening, not a confirmed fix for the reported `spawn EBADF`, which could not be reproduced across Node 22/24, launchd-style stdio, high concurrency, or starved fd limits, and rewrites nothing for ffprobe. Reported by [@KoenM9264](https://github.com/KoenM9264).

## 1.5.21 — 2026-06-27

### Fixed
- **`brew cleanup` failing on root-owned `.pyc`** (#86): the CLI wrapper now sets `PYTHONDONTWRITEBYTECODE=1`, so Python no longer writes `__pycache__` into the Homebrew Cellar. Previously, running the CLI as root (e.g. `sudo immich-accelerator ...`) left root-owned bytecode in the keg that `brew cleanup` couldn't remove. Reported by [@shtefko](https://github.com/shtefko). After upgrading, clear any existing root-owned files once: `sudo chown -R $(whoami):admin /opt/homebrew/Cellar/immich-accelerator`.

## 1.5.20 — 2026-06-26

### Docs
- **README house style**: added badges, a Star History chart, and License/Credits sections, and aligned the footer to the canonical form. Documented that Immich's `Transcoding video ... without hardware acceleration` log is expected and benign on macOS (the ffmpeg wrapper does the VideoToolbox encode; Immich has no VideoToolbox option to report). Reported by [@shtefko](https://github.com/shtefko) (#84).
- **README slimmed**: Troubleshooting is now a collapsible symptom index (`<details>`), and the Split deployment guide moved to `docs/split-deployment.md` with a short pointer. The common path reads top-to-bottom without scrolling past the long tail.
- **README polish**: promoted the status from Alpha to Beta (in daily use), de-duplicated the Commands table (the `immich-accelerator` prefix is stated once, not on every row), and removed all em-dashes.

## 1.5.19 — 2026-06-24

### Fixes
- **`brew services stop`/`restart` now stop ML and the dashboard too, not just the worker (#81 follow-up).** v1.5.18's stop handler used the normal sequential shutdown, which waits up to 5s per service; launchd SIGKILLs the watcher only a few seconds after signalling it, so the handler was cut off after the worker and left ML + dashboard running. The handler now signals all services up front, so they all stop even under launchd's short grace.

## 1.5.18 — 2026-06-24

### Fixes
- **Media-readiness gate no longer refuses a writable split setup (#80).** The gate checked writability at the media *root*, but Immich only writes to the subdirs (`upload`, `thumbs`, …) — a split deployment can have a root-owned, non-writable media root (e.g. a `/data` synthetic link) while the subdirs are fully writable. The gate now places/verifies its marker across the media root *and* Immich's standard subdirs (root first, for back-compat), testing writability where Immich actually writes. A genuinely missing/unmounted root still correctly refuses. Reported by [@shtefko](https://github.com/shtefko).
- **`brew services stop`/`restart` now actually stop the worker (#81).** The worker, ML, and dashboard run detached, so they survived when launchd signalled only the watcher — a stop or restart left them running. The watcher now traps SIGTERM/SIGINT and stops its services before exiting, so the service lifecycle behaves as expected. Reported by [@shtefko](https://github.com/shtefko).
- **`immich-accelerator start` now also starts the dashboard.** Previously only `watch`/brew-services brought it up. Reported by [@shtefko](https://github.com/shtefko).

## 1.5.17 — 2026-06-23

### Fixes
- **`brew upgrade` now actually takes effect.** The worker and ML service run detached, so they survived a `brew services restart` — a fresh watcher would adopt the still-running *old-code* worker, and an upgrade silently didn't apply until a full manual stop/start. The watcher now stamps the version each worker starts with, restarts a worker found running stale code, and (in service mode) notices when the installed version on disk changes and relaunches itself so the new code — shims and fixes — comes up on a fresh worker within ~30s. No manual restart needed when running as a service. README updated.

## 1.5.16 — 2026-06-23

### Features
- **Media-readiness gate: don't start until the real media root is mounted (default on).** On a network-mounted media root, the worker could start before the mount came up and write thumbnails into a local placeholder directory that the mount later masks (silent data loss). The worker now drops a small marker file in the media root on first start and verifies it on every subsequent start; if the marker is missing — a placeholder, or the mount isn't up yet — it refuses to start (the watch loop retries, so it comes up as soon as the mount appears). Mount-agnostic (works for local, NFS, and SMB), runs before the ML service so a not-ready mount never orphans it, and probes in a timeout-bounded subprocess so a hung mount can't wedge startup. Opt out with `"require_media_ready": false`.

## 1.5.15 — 2026-06-23

### Fixes
- **Keep remote Postgres connections alive in split deployments (#74).** When the worker and the database sit on different network segments, a stateful firewall or NAT can silently reap an idle connection; the worker then hangs on the next read until `read ETIMEDOUT` and doesn't recover (intermittent, since only idle connections get reaped). Immich doesn't expose a keepalive setting, so the worker now preloads a small shim that enables TCP keepAlive on every `pg` connection, keeping the socket warm so it isn't dropped. No-op for same-host setups; Immich's source is untouched. Tunable/disable via `IMMICH_ACCEL_PG_KEEPALIVE` / `IMMICH_ACCEL_PG_KEEPALIVE_MS`. Reported by [@shtefko](https://github.com/shtefko).

## 1.5.14 — 2026-06-23

### Fixes
- **Actionable error when a fresh split deployment can't import geodata (#73).** On a split setup whose frontend ran api-only from the start, the accelerator is the first microservices worker to run, so it attempts Immich's one-time reverse-geocoding (geodata) import — a large bulk insert that can break over a network DB connection (`write EPIPE`), leaving the worker in a silent crash-restart loop. The worker log is now scanned on failure: when this signature is detected, the accelerator prints the cause and the fix (initialize geodata once on the frontend, then switch back to `IMMICH_WORKERS_INCLUDE=api`) instead of a raw stack trace. Documented in the split-deployment guide. Reported by [@shtefko](https://github.com/shtefko).

## 1.5.13 — 2026-06-21

### Fixes
- **Fix misplaced OCR bounding boxes; sync the ML service to upstream.** OCR boxes were emitted in pixel coordinates, but Immich expects normalized 0–1 coordinates, so recognized-text boxes rendered in the wrong place. The bundled `immich-ml-metal` is updated to upstream `main` (carrying our `mlx<0.31.2` pin), which fixes the bbox calculation and brings ~2 months of upstream improvements: ViT-L-14 auto-conversion to MLX with an open_clip fallback, face-recognition CoreML provider tuning (MLProgram/ANE), CLIP model load moved off the event loop, and new model mappings. Reported by [@shtefko](https://github.com/shtefko) (immich-ml-metal#2).

## 1.5.12 — 2026-06-19

### Fixes
- **Cap service logs so they can't grow unbounded.** `worker.log`/`ml.log` were opened in append mode and never rotated — a worker spewing stack traces for unsupported files (e.g. videos mislabeled `.heic`) had grown one log to 10GB. Each log is now capped at 200MB: the `watch` loop rotates in place every cycle, and `start` rotates before (re)opening. Rotation truncates the existing file rather than renaming it, so it works while the worker holds the file open (append mode), and the last 2000 lines of context are preserved.

## 1.5.11 — 2026-06-16

### Fixes
- **Dashboard progress now matches Immich's own counts (#68)**. Per-stage completion could read over 100% (e.g. "Neural Engine — 102.1%") and was generally inaccurate: the done-counts were taken from side tables (`smart_search`, `asset_job_status`) unfiltered — including rows left behind by deleted/hidden assets — and divided by a single asset total. Each bar now counts over the **same population Immich itself uses** (per `asset-job.repository.js`): thumbnails/OCR over live non-hidden assets, CLIP/faces over assets-that-have-a-preview, video over live non-hidden videos. Done can no longer exceed total, and the percentages line up with Immich's Jobs page. (A 100% clamp remains as a safety net.) Reported by [@Rustymage](https://github.com/Rustymage).

## 1.5.10 — 2026-06-14

### Fixes
- **Generate thumbnails for HEIC photos (#62)**. Sharp's prebuilt libvips on macOS bundles libheif without an HEVC decoder (AVIF only), so iPhone HEICs failed to decode (`bad seek` / "compression format has not been built in") and never got thumbnails. The native worker now routes HEVC-HEIC files through Apple's ImageIO (`sips`) before Sharp, via a preloaded module that wraps `sharp` — Immich's source is untouched. Handles tiled iPhone HEICs that even system libheif rejects (its iref security limit). AVIF, JPEG, and everything else are unaffected. Reported by [@goldhandconsultancy](https://github.com/goldhandconsultancy).

## 1.5.9 — 2026-06-14

### Fixes
- **Fix a regression in 1.5.8's upload detection (#62, #64)**. 1.5.8 returned the resolved media location as the detected value, which combined with the start-time path check to block `start` with a false "path mismatch" even after a correct setup. Detection now keeps the raw `IMMICH_MEDIA_LOCATION` value (the effective path is still used internally to pick the mount), and only bind mounts are considered. Upgrading from 1.5.8 is recommended.

## 1.5.8 — 2026-06-14

### Fixes
- **Detect the upload mount when uploads live at `/data` (#62)**. Detection only matched a Docker mount whose destination contained `/upload`, so the modern Immich default — `${UPLOAD_LOCATION}:/data` with no `IMMICH_MEDIA_LOCATION` set — reported "Upload: not detected". Detection now resolves the media location the way Immich itself does (`storage.service.js`: explicit `IMMICH_MEDIA_LOCATION`, else whichever of `/data` or `/usr/src/app/upload` is mounted) and reports the matching mount. Reported by [@goldhandconsultancy](https://github.com/goldhandconsultancy).

## 1.5.7 — 2026-06-13

### Fixes
- **Detect the media root correctly when a storage label is set (#61)**. The split-deployment path check assumed Immich's `upload/<uuid>/` layout and mis-detected a date-nested folder (e.g. `…/library/Anthony/2026/06`) for anyone using a storage label or custom storage template — the suggested `upload_mount` would have gone stale next month. Detection now follows Immich's own path builder (`<MEDIA>/library/<label|uuid>/…`) and resolves the true media root.
- **Don't suggest an impossible synthetic link (#61)**. macOS synthetic links can only create a single top-level name, so the previous guidance to mirror Docker's container-default `/usr/src/app/upload` could never work. The mismatch warning now offers achievable routes: a synthetic link when the media root is top-level, or re-pointing `IMMICH_MEDIA_LOCATION` first when it isn't. Suggested commands use `printf` so the tab separator is portable across bash and zsh.
- **Validate the `/build` synthetic entry by content, not file existence (#61)**. A hand-edited `/etc/synthetic.d/immich-accelerator` (e.g. a manual upload-path entry) was treated as "build link configured," so the required `/build` entry was silently skipped and Microservices came up red after reboot. Setup now checks for the actual `build` entry and appends it if missing, preserving any foreign lines. Reported by [@Rustymage](https://github.com/Rustymage).

## 1.5.6 — 2026-06-11

### Fixes
- **Default local DB/Redis host to 127.0.0.1 instead of localhost (#59)**. On macOS, `localhost` can resolve to `::1` (IPv6) first while the generated Docker stack publishes Postgres/Redis on `127.0.0.1` only, so connections could fail or stall. Auto-detected local setups now use `127.0.0.1`; remote and manual configs are unchanged. Contributed by [@hiisukun](https://github.com/hiisukun).

### CI
- **Bump GitHub Actions to Node 24 runtimes (#60)**. `checkout` v4 → v6, `setup-python` v5 → v6, ahead of GitHub's June 16 forced Node 24 migration.

## 1.5.5 — 2026-06-10

### Fixes
- **Fix install and upgrade flow for Homebrew 5.1.15+ tap trust enforcement.** Homebrew now refuses to load formulas from untrusted third-party taps: `brew install immich-accelerator` after a bare `brew tap` hard-fails for new users, and existing taps are silently skipped by `brew outdated`/`brew upgrade` — installs go stale with no warning. Quick start now uses the fully-qualified `brew install epheterson/immich-accelerator/immich-accelerator` (which Homebrew accepts without prior trust) plus `brew trust` so upgrades keep working. The formula caveats now mention the trust step, and the README documents both failure modes and how to update the accelerator itself.

## 1.5.4 — 2026-06-09

### Features
- **Support authenticated Redis (#56)**. The native worker now forwards `REDIS_PASSWORD` and `REDIS_USERNAME` to Immich, so deployments that require a Redis password (e.g. TrueNAS) or ACL auth work. Contributed by [@exkuretrol](https://github.com/exkuretrol).

## 1.5.3 — 2026-06-03

### Fixes
- **Fix root-owned files from Docker containers (#52)**. Fresh installs now offer to run the Immich server container as the current user, preventing root-owned files in bind-mounted directories. Contributed by [@hiisukun](https://github.com/hiisukun).
- **Graceful uninstall when root-owned files exist**. `uninstall` now explains the problem and suggests `sudo rm -rf` instead of crashing with a raw PermissionError.
- **Fix `/etc/synthetic.d` permissions**. A tight root umask could leave the directory unsearchable by non-root users, breaking the `/build` firmlink check.
- **Compose project named "immich"**. Was defaulting to "docker" (the parent directory name).

## 1.5.2 — 2026-06-02

### Fixes
- **Fix watchdog spawning duplicate workers (#51)**. Immich 2.7+ sets `process.title='immich'`, so the parent node PID exits while child processes keep running. PID tracking now falls back to scanning for live `immich` processes, preventing the watchdog from spawning duplicates. Stop also kills all orphaned immich processes.

## 1.5.1 — 2026-05-25

### Fixes
- **HEVC VideoToolbox output now always uses Apple-compatible hvc1 tag (#48)**. ffmpeg defaults to hev1 for HEVC, which Apple's decoder rejects. The wrapper now injects `-tag:v hvc1` when encoding HEVC via VideoToolbox if the caller doesn't specify it.

## 1.5.0 — 2026-05-19

### Features
- **One-command fresh install.** `immich-accelerator setup` on a bare Mac now sets up everything — installs OrbStack if no Docker is found, creates the Immich Docker stack, configures the native worker, and starts all services. Two questions: where your photos are, where Immich should store its data. No manual docker-compose editing.
- **Managed Docker stack.** The generated compose file lives at `~/.immich-accelerator/docker/`. Re-running setup detects it and restarts if stopped, without re-prompting.

## 1.4.13 — 2026-05-18

### Fixes
- **UHDR JPEG thumbnails failing (#44)**. Sharp was building from source against system libvips which has a UHDR loader that breaks JPEG auto-detect. Now installs the official pre-built darwin-arm64 binary from npm, which bundles vips 8.17.3 without the UHDR loader. Matches stock Immich Docker behavior. Existing installs: `immich-accelerator setup` to trigger a rebuild.

## 1.4.12 — 2026-05-16

### Fixes
- **Startup validates database and Redis connections with real queries (#42)**. Instead of just checking TCP connectivity, the preflight now runs `psql SELECT 1` and `redis-cli PING`. Surfaces the actual error (auth failure, port conflict, connection reset) with actionable guidance instead of letting the worker crash with a raw ECONNRESET.
- **Auto-creates missing media subdirectories on startup (#43)**. If `upload/`, `thumbs/`, `encoded-video/`, etc. are missing under `IMMICH_MEDIA_LOCATION`, the preflight creates them with `.immich` markers so Immich's StorageService doesn't crash.

## 1.4.11 — 2026-04-27

### Improvements
- **Environment preflight checks on start.** Auto-detects and fixes common issues before launching the worker: ImageMagick HEIC codec (auto-reinstalls), NFS mount accessibility, DB/Redis connectivity for split setups. Runs silently when everything is healthy.

## 1.4.10 — 2026-04-25

### Fixes
- **CLIP/smart search crashes on MLX 0.31.2 (#38)**. MLX 0.31.2 introduced a threading regression that crashes with "no Stream(gpu, 0)" during CLIP inference. Pinned `mlx<0.31.2` until upstream fixes it. Existing installs: `brew reinstall immich-accelerator`.
- **ML submodule updated** with face embedding batch-dim fallback, CLIP model-swap retry, and gpu_lock clarification from upstream code review.

## 1.4.9 — 2026-04-23

### Fixes
- **iPhone 15+ Ultra HDR images failed thumbnail generation (#36)**. Sharp was using a pre-packaged binary without libultrahdr support. Now builds from source against Homebrew's libvips which includes it. Existing installs: run `immich-accelerator setup` to trigger a rebuild.

## 1.4.8 — 2026-04-18

### Improvements
- **Dashboard shows worker memory usage.** "Microservices Worker (450 MB)" next to the service status so memory growth during long thumbnail runs is visible (#33).
- **Human-readable API error messages.** Dashboard now shows specific messages for common failures (auth rejected, connection refused, timeout, empty response) instead of raw Python exceptions.

## 1.4.7 — 2026-04-17

### Fixes
- **Homebrew formula failed to install on every release since v1.4.4 (#31)**. The CI workflow that generates the formula used a bash heredoc containing backticks and em-dashes. Backticks triggered command substitution on the runner, em-dashes got mangled through the locale. Brew's Ruby installer rejected the resulting invalid UTF-8. Replaced with plain ASCII.

## 1.4.6 — 2026-04-16

### Fixes
- **ML service silently failed to start after brew upgrade (#29)**. Config stored a versioned Cellar path for `ml_dir` which gets deleted on upgrade. `cmd_start` and `cmd_watch` now auto-resolve `ml_dir` via the stable `/opt/homebrew/opt/` symlink on every run. Warns loudly when the ML venv is missing instead of silently skipping.
- **Dashboard showed "Idle" while Immich was processing (#28)**. The `/api/jobs` call had a 2s timeout that caused intermittent failures under load, and errors were silently swallowed. Dashboard now shows the actual error when the API is unreachable, displays queue counts matching Immich's admin panel, and bumps the timeout to 5s.

## 1.4.5 — 2026-04-15

### Fixes
- **Database backups were silently 0 bytes (#24)**. Immich pipes `pg_dump` through `gzip --rsyncable`, which Apple's BSD gzip doesn't support. `pg_dump_shim.js` now reroutes those calls to Homebrew's GNU gzip (or strips the flag as fallback). The formula now `depends_on "gzip"` so fresh installs get GNU gzip automatically.
- **Watchdog could kill unrelated processes**. `_kill_stale_processes` matched any command line containing the substring `immich`. Replaced with precise patterns for the canonical worker (`node … dist/main.js`) and ML service (`python -m src.main`) launch shapes.

### Test infrastructure
- **Isolated E2E Immich stack** (`scripts/e2e-stack.yml` + `e2e-stack.sh`). Dedicated postgres / redis / api-only Immich server on port-shifted loopback addresses with throwaway state. The VM harness now requires this stack and refuses to run against prod Immich.
- **Real-data backup integration test** that runs `pg_dump | gzip --rsyncable` through the shim against the isolated Postgres and asserts the output is a valid non-empty pg_dump.

## 1.4.4 — 2026-04-14

### Fixes
- **Homebrew formula pulled node 25, breaking sharp on every fresh install**: v1.4.x shipped with `depends_on "node"` in the generated formula. Homebrew's default `node` formula tracks mainline (currently 25.x), but Immich 2.7.x pins `engines.node = 24.14.1` and `sharp@0.34.5`'s native addons fail to load on node 25 with a `NODE_MODULE_VERSION` mismatch. Every fresh `brew install immich-accelerator` + `immich-accelerator start` hit an opaque worker crash at `require('sharp')` mid-Nest-bootstrap that looked like an Immich bug. Fix: pin `depends_on "node@22"` in the formula template and teach `find_node()` to look under `/opt/homebrew/opt/node@22/bin/node` (keg-only — no `/opt/homebrew/bin` symlink).
- **`find_node()` accepted unsupported node majors silently**: previously it returned the first `node` binary it found, regardless of version. Now filters to `SUPPORTED_NODE_MAJORS = (22, 24)` and installs `node@22` if nothing compatible is present.
- **`_rebuild_sharp()` swallowed rebuild failures**: logged `log.error` and returned, letting the worker start and crash later with an unrelated-looking stack. Now raises `RuntimeError` with the rebuild stderr tail and a remediation pointing at `brew install node@22`.

### Upgrade resilience (catches future drift)
- **Node preflight in `start`**: every `immich-accelerator start` now re-resolves node via `find_node()`, updates `config["node"]` if the path changed, and compares against Immich's `engines.node` parsed from `package.json`. Catches the `brew upgrade` drift pattern where node silently jumps majors and breaks sharp, with a clear "install node@22" error before the worker ever spawns.
- **Sharp load preflight in `start`**: spawns `node -e "require('sharp')"` against the server dir. If it fails, auto-attempts a rebuild and retries. If the retry still fails, hard-errors with remediation. This turns "opaque worker crash 10+ seconds into Nest bootstrap" into a 1-second clearly-labeled check.

### Test coverage
- `tests/test_fresh_install.py::TestNodeVersionPreflight` — 11 new unit tests covering `_node_major_version`, `find_node` version filtering, `_check_node_engines_compat` with real stubbed node binaries, `_verify_sharp_loads` error reporting, and a static check that the CI-generated Homebrew formula pins `node@22`.
- `scripts/e2e-fresh-install.sh` step 1b — asserts `find_node()` on a real VM returns a node in `SUPPORTED_NODE_MAJORS`. Would have caught the v1.4.x regression on the first E2E run.
- `scripts/e2e-fresh-install.sh` step 3b — runs the full sharp preflight (`_check_node_engines_compat` + `_verify_sharp_loads`) against the extracted Immich server in the VM.
- `scripts/e2e-fresh-install.sh` steps 9–16 — **real execution coverage**: start ML in `STUB_MODE`, hit `/ping` + `/health` + `/predict` for actual JSON render (catches any `ORJSONResponse` regression), run `immich-accelerator ml-test` against the stub, verify the `NODE_OPTIONS` pg_dump shim actually loads in a real node process, start the real worker and wait for the `Immich Microservices is running` Nest-bootstrap marker, run the dashboard against the live worker and confirm `worker.alive=true`, verify the `status` subcommand reports the running PID, verify `stop` cleanly terminates + is idempotent, verify a second `start` after `stop` reaches Nest bootstrap again.
- `scripts/e2e-bootstrap-vm.sh` — installs `node@22` instead of Homebrew-default `node`, sets up the `/build` synthetic firmlink via dual `/etc/synthetic.d/` + `/etc/synthetic.conf` entries (some macOS VM images only honor the legacy location), reboots the VM to activate the firmlink, and verifies `/build` resolves post-reboot before saving the base snapshot. pip install now retries 3× on VM DNS flakes.

## 1.4.3 — 2026-04-14

### Fixes
- **NODE_OPTIONS shim path broken in v1.4.2 (#24 follow-up)**: The v1.4.2 commit that "polished" the pg_dump shim wrapping wrapped the path in single quotes, thinking Node would unquote them. Node doesn't — it splits `NODE_OPTIONS` on whitespace and takes the literal characters. The quotes became part of the filename and every worker start failed with `Cannot find module ''/opt/homebrew/Cellar/…/pg_dump_shim.js''`. Fix: wrap the path in **double** quotes, which is the only form Node's `NODE_OPTIONS` tokenizer honors universally (single quotes and backslash escapes both fail — both verified empirically against Node 25.2). Verified end-to-end against a real v1.4.2 brew install on an M4 Mac — shim loads, `pg_dump (PostgreSQL) 18.3` runs.
- **ORJSONResponse crash in ML service (#20 tail)**: The v1.3.4 commit dropped `orjson` from `ml/requirements.txt` with an incorrect commit message claiming "not imported by our code." `main.py` imports `ORJSONResponse` from `fastapi.responses` and uses it in 3 places, and FastAPI's `ORJSONResponse.render()` asserts `orjson is not None` at render time — every `/predict` request crashed with `AssertionError: orjson must be installed to use ORJSONResponse`. Fix: swap to stdlib-backed `JSONResponse`, keeping the `orjson` drop (which was correct — its wheel broke Homebrew's dylib fixup). Verified end-to-end: ml-test passes 4/4 on real CLIP + OCR requests with no orjson in the venv.

### Regression guards (test coverage the v1.4.2 VM E2E didn't have)
- Static check: `ml/src` uses `ORJSONResponse` only if `ml/requirements.txt` pins `orjson` — would have caught the v1.3.4 half-fix instantly.
- Real-node integration: generate the exact `NODE_OPTIONS` string `cmd_start` builds, spawn `node --require` against a sentinel shim, assert it loads. Would have caught the v1.4.2 quoting bug before merge.
- Static check: `cmd_start`'s shim-path escaping uses backslash form, not shell quoting.

## 1.4.2 — 2026-04-13

### Fixes
- **Path-mismatch probe false positive (#19 follow-up)**: The v1.4.1 split-setup probe queried `/api/libraries` as its primary signal, but that endpoint only returns **external** libraries in Immich 2.7+ — the upload library (where web-UI uploads land) is implicit at `IMMICH_MEDIA_LOCATION` and doesn't appear there. Result: any install with an external library plus a correctly-set `upload_mount` got blocked at `immich-accelerator start` with a false "path mismatch" error. The probe now parses an upload-library asset's `originalPath` (filtering `libraryId: null`) and skips external-library assets entirely. If no upload assets exist yet, the check is skipped — nothing to compare against.
- **External library path validation**: The probe now also checks every external library's `importPath` against the Mac filesystem. Missing paths produce a non-fatal warning per library with the library name and guidance to mount or synthetic-link them. Upload-library mismatch remains fatal (thumbnails WILL 404), external-library inaccessibility is advisory (worker can still process uploads + any libraries whose paths do resolve).
- **pg_dump ENOENT on database backup (#24)**: Immich's `DatabaseBackupService` hardcodes `/usr/lib/postgresql/${version}/bin/pg_dump` in its dist, and on macOS that path doesn't exist, so the native microservices worker fails every backup cycle with ENOENT. `/usr/lib/` is SIP-protected and there's no env-var escape hatch in Immich's code. Fix: a tiny Node runtime shim (`immich_accelerator/hooks/pg_dump_shim.js`) that monkey-patches `child_process.spawn`/`spawnSync`/`execFile` to rewrite the Linux postgres client path to `/opt/homebrew/opt/libpq/bin/` at call time. The shim is preloaded via `NODE_OPTIONS=--require …` when we launch the worker. **Immich's JS source on disk is never touched** — the same interposition pattern we already use for the ffmpeg wrapper, applied at the Node module layer. Verified end-to-end on a real Mac with node + libpq 18.3.

### Docs
- **Split deployment clarity**: Reworked the Split deployment section of the README to lead with the one requirement everyone needs to get right — both machines see the same files at the same absolute paths via a shared filesystem (NFS/SMB). There is no HTTP transport of thumbnails between hosts; the worker reads/writes directly to disk. Surfaced because a v1.4.1 user interpreted "match paths" as string matching. Also dropped the long-stale v0.x and v1.2.x migration sections.

### Test infrastructure
- **VM bootstrap script**: Fixed three edge cases that kept the tart-based E2E harness from running cleanly — trap composition bug that left stale VMs behind, stdin-race on heredoc-over-ssh that silently dropped pip install commands, and `brew update` network flakiness aborting bootstrap. The harness is now proven end-to-end against live Immich.

## 1.4.1 — 2026-04-12

### Fresh-install fixes
- **Dashboard ModuleNotFoundError** (#17): Homebrew formula wrapper now runs the CLI under the ML venv's Python instead of stock `python@3.11`. The dashboard's lazy `fastapi`/`uvicorn` imports now resolve on any fresh Mac — previously they only worked if the user happened to have the packages installed globally. Also added a `brew test` block that force-loads `dashboard.create_app` so this class of bug gets caught at audit time, not in the wild.
- **Missing corePlugin on OCI download** (#18): Re-fix of a regression from the v1.3.3 fix. The layer loop had a `size_mb < 1` early-break shortcut that fired *before* examining the current layer — stranding the tiny corePlugin COPY layer. Replaced with a version-aware break (`_has_everything`) that requires `corePlugin/manifest.json` for Immich 2.7+. Verified end-to-end against a live ghcr.io pull.

### Test coverage
- Added `tests/test_fresh_install.py` — unit tests for the layer-break logic, a static check that `fastapi`/`uvicorn` stay pinned in `ml/requirements.txt`, an AST check that `dashboard.py` has no top-level third-party imports, and a slow integration test that builds a pristine venv and confirms `create_app` works with only `fastapi`+`uvicorn` installed.
- **CI now runs on macOS 14** (Apple Silicon) in addition to Ubuntu. The `fresh-install-macos` job catches "works on my machine" bugs before shipping.

## 1.4.0 — 2026-04-09

- **libpq as Homebrew dependency**: `psql` now installed automatically via `depends_on "libpq"` in the formula — works for both new installs and upgrades, not just setup.
- **Published GitHub releases**: Releases are now published automatically (not draft).

## 1.3.9 — 2026-04-09

- **Draft GitHub releases**: Merging to main now creates a draft GitHub release with changelog notes and upgrade instructions. Review and publish when ready.

## 1.3.8 — 2026-04-09

- **Dashboard DB connectivity**: Dashboard now logs clear errors when it can't reach Postgres (missing psql, wrong port binding, unreachable host) instead of silently showing empty data.
- **Setup installs libpq**: `psql` client installed automatically for dashboard DB queries. Previously only worked on same-machine setups via docker exec.
- **Port instructions**: Setup now suggests open port binding (`5432:5432`) instead of localhost-only (`127.0.0.1:5432:5432`), with a note to restrict if same-machine.

## 1.3.7 — 2026-04-08

- **Fully automated releases**: Merging to main now auto-tags and updates Homebrew formula — no manual steps.

## 1.3.6 — 2026-04-08

- **Homebrew formula fix**: Move ML pip install to `post_install` phase — fixes dylib fixup errors on all Rust-compiled Python extensions (pydantic_core, tokenizers, etc.), not just orjson.
- **CI workflow**: Formula template now generates `post_install` correctly so future releases don't regress.
- **Docs**: Clarify NAS+Mac path mapping with two concrete options — match Mac paths in Docker, or use macOS synthetic links to match Docker paths on Mac (zero Docker changes).

## 1.3.5 — 2026-04-08

### Bug fixes
- **jellyfin-ffmpeg auto-detect**: No longer hardcodes a specific version URL that 404s when upstream updates. Now parses the repo directory listing for the latest build.
- **Homebrew formula**: Move ML venv pip install to `post_install` phase to avoid Homebrew's dylib fixup errors on Rust-compiled Python extensions.
- **Cleanup**: Remove stale local formula copy (real formula lives in tap repo, auto-updated by CI).

## 1.3.4 — 2026-04-08

### Bug fixes
- **Homebrew install fix**: Drop `orjson` dependency — binary wheel broke Homebrew's dylib fixup. Not imported by our code; FastAPI uses stdlib json as fallback. Fixes #7.
- **Synthetic link migration**: Migrate legacy `/etc/synthetic.conf` entry to `/etc/synthetic.d/immich-accelerator`. Uninstall now cleans both locations.

## 1.3.3 — 2026-04-07

### Bug fixes
- **Plugin WASM paths**: Fix Immich 2.7+ crash in split-worker setups. Uses macOS synthetic firmlink (`/build` → `~/.immich-accelerator/build-data`) so both Docker and native workers resolve the same plugin paths. No database modifications. Setup prompts for sudo once; `uninstall` cleans it up.
- **OCI extraction**: Fix build data landing in wrong directory (`build/` instead of `build-data/`). Tar member paths are now rewritten during extraction.
- **Missing corePlugin**: OCI download no longer skips small image layers, so the corePlugin WASM (in its own Docker COPY layer) is always extracted.

## 1.3.2 — 2026-04-07

- Yanked — used direct DB manipulation for plugin path fix. Replaced by v1.3.3 firmlink approach.

## 1.3.1 — 2026-04-05

- **Homebrew install**: `brew tap epheterson/immich-accelerator && brew install immich-accelerator`. Installs deps, creates `immich-accelerator` command in PATH, supports `brew services start` for auto-launch.
- Formula at [epheterson/homebrew-immich-accelerator](https://github.com/epheterson/homebrew-immich-accelerator).

## 1.3.0 — 2026-04-04

### Module renamed
- `python3 -m immich_accelerator` (was `python3 -m accelerator`). Clearer what it is.

### One-command setup
- `git clone --recursive && cd && python3 -m immich_accelerator setup` does everything.
- Auto-installs: Homebrew, Node.js, libvips, Python 3.11, ML venv + dependencies, jellyfin-ffmpeg.
- Extracts server from Docker, rebuilds Sharp for macOS.
- Shows docker-compose changes, opens editor, retries connection until Docker is configured.
- Auto-starts worker + ML service after setup.
- Offers to install launchd services (worker + dashboard) for auto-start on login.
- Quick start reduced from 4 manual steps to: clone, setup, done.
- `uninstall` command: cleanly removes services, launchd config, accelerator data, and ML venv. Immich data and Docker untouched.

## 1.2.2 — 2026-04-04

- Setup offers to install Homebrew, Node.js, and libvips if missing. Zero manual prerequisites beyond Python 3.11.
- OrbStack Docker path detected automatically.

## 1.2.1 — 2026-04-04

- **jellyfin-ffmpeg**: Setup now downloads the same ffmpeg binary Immich uses in Docker (jellyfin-ffmpeg, macOS arm64). Includes `tonemapx` natively — HDR video thumbnails are now identical to Docker output. No more Homebrew ffmpeg patching or formula editing.
- **Simplified ffmpeg wrapper**: With jellyfin-ffmpeg handling `tonemapx` natively, the wrapper only remaps encoders to VideoToolbox. Reduced from 120 lines to 50.
- **Requirements simplified**: No longer need `brew install ffmpeg` or libwebp formula patching. Just Node.js, libvips, and Python 3.11+.
- **Known differences reduced**: ffmpeg row in the differences table now shows "Identical" — same binary, same filters, same output.

## 1.2.0 — 2026-04-04

### Dashboard
- Chip-as-card layout: each card represents a silicon unit (CPU, GPU, Neural Engine, VideoToolbox) with its tasks inside. Neural Engine shows Face Detection and OCR with individual progress bars and counts.
- Excludes hidden assets (Live Photo motion files) from progress — matches Immich's actual processing scope.
- Shows 100% when all processable assets are complete. Unprocessable files (corrupt, stubs) tracked as "skipped" instead of dragging percentage below 100%.
- Video Transcode shows "N transcoded" instead of misleading ratio against total videos.

### Housekeeping
- PLAN.md removed from repo (local planning doc, gitignored)
- Pre-push hook enforces VERSION > remote + CHANGELOG entry

## 1.1.0 — 2026-04-03

### Setup: remote and manual modes
- **Remote Immich** (`setup --url http://nas:2283 --api-key KEY`) — queries the Immich API for version, prompts for DB/Redis connection details. Docker on the Mac is optional — if available it pulls the image; if not, it guides you through extracting the server on your NAS and importing with `--import-server`.
- **Manual config** (`setup --manual`) — creates a config template at `~/.immich-accelerator/config.json` for direct editing. Full control, zero auto-discovery.
- **Server import** (`setup --import-server PATH`) — import server files from a directory or tarball extracted on a remote host. No Docker needed on the Mac.

### Web dashboard
- Real-time monitoring at `http://your-mac:8420` with live processing rates and ETAs
- Service health indicators (worker, ML, Docker)
- Re-queue Missing button (triggers all job queues via Immich API)
- Apple Silicon hardware utilization display
- Mobile-friendly layout

### FFmpeg fixes
- **libwebp encoder validation** — setup now checks for `libwebp`, `h264_videotoolbox`, and `hevc_videotoolbox` encoders. Without libwebp, all video thumbnails fail silently.
- **tonemapx → tonemap remap** — Immich's Docker ffmpeg (jellyfin-ffmpeg) has a custom `tonemapx` filter for HDR→SDR. Homebrew ffmpeg doesn't. The wrapper now remaps to upstream `tonemap` + `format` filters for HDR video thumbnails.
- **Two-pass -preset handling** — `-preset` is now correctly stripped for VideoToolbox regardless of argument order.
- **Debug logging** — ffmpeg wrapper logs rewritten commands to `~/.immich-accelerator/logs/ffmpeg-wrapper.log`.

### Fixes
- Sharp rebuilt against system libvips (Homebrew) instead of prebuilt darwin binaries. Handles corrupt HEIF files correctly, matching Docker's behavior.
- Stale process cleanup on `start` — kills orphaned immich/ML processes from previous runs.
- Dashboard uses config values for DB queries instead of hardcoding container/user/db names.
- `cmd_start` always uses config DB password (not stale Docker detection).
- `cmd_watch` uses `extract_immich_server` return value instead of reconstructing path.
- Rate calculations use `time.monotonic()` consistently (immune to NTP/DST clock adjustments).
- API key preserved across `setup` re-runs.
- Submodule pointer fixed (clone --recursive works).

### Documentation
- "Known differences from Docker" section in README — comprehensive table of every deviation from stock Immich.
- Split deployment (NAS + Mac) documentation updated for new setup modes.
- Dashboard section with screenshot.

### Both versions visible
- Dashboard header shows both "Accelerator v1.1.0" and "Immich v2.6.3" badges.
- VERSION file is single source of truth, read by both CLI and dashboard.

## 1.0.0 — 2026-04-01

Major rewrite. The project is now **Immich Accelerator** — runs Immich's own microservices worker natively on macOS instead of custom thumbnail/ffmpeg components.

### What's new
- **Native microservices worker** — Immich's own code extracted from Docker, run bare metal on macOS with full hardware access
- **VideoToolbox video transcoding** — ffmpeg wrapper remaps software encoders to hardware (h264_videotoolbox, hevc_videotoolbox). No Immich patches needed.
- **Accelerator CLI** — `setup`, `start`, `stop`, `status`, `watch`, `update`, `logs`
- **Container extract approach** — server copied from Docker image, always version-matched. Sharp native binary + libvips for HEIF swapped for macOS. No source builds.
- **IMMICH_MEDIA_LOCATION** — Immich's official env var for path mapping. Zero sudo.
- **Auto-update** — detects Immich version changes on start and re-extracts
- **Watchdog** — `watch` command monitors and auto-restarts crashed services
- **Metal concurrency** — shared gpu_lock serializes MLX CLIP (thread-safety bug in MLX), Vision framework runs lock-free on ANE
- **HEIF/HEIC support** — Sharp libvips darwin binary includes full format support

### Hardware utilization (M4 24GB)
| Silicon | Used for | Rate |
|---------|----------|------|
| Metal GPU | CLIP embeddings (MLX) | ~700/min |
| Neural Engine | Face detection + OCR (Vision) | ~200 + 700/min |
| VideoToolbox | Video encode/decode | Hardware-accelerated |
| CPU (NEON SIMD) | Thumbnails (Sharp/libvips) | ~400/min |
| CPU / CoreML | Face embedding (ONNX) | Lock-free, parallel |

### What's removed
- Custom thumbnail worker (replaced by Immich's own Sharp running natively)
- FFmpeg proxy and wrapper scripts (replaced by lightweight ffmpeg wrapper)
- Direct database writes for thumbnails (native worker uses Immich's own job pipeline)

### What's unchanged
- ML service (immich-ml-metal) — native ML via MACHINE_LEARNING_URL

### ML service updates
- Concurrent inference: CLIP, face detection, OCR run simultaneously across GPU/ANE/CPU
- Batched face embeddings: single ONNX call for N faces
- In-memory CLIP: eliminated temp file I/O
- Metal concurrency fix: shared gpu_lock prevents MLX + Vision crashes
- 29 tests

## 0.1.0–0.1.8 — 2026-03-23 to 2026-03-30

Initial release and iterations. Custom thumbnail worker, ffmpeg proxy, ML service. See git history for details.
