#!/bin/bash
# VideoToolbox ffmpeg wrapper for Immich Accelerator
#
# Remaps software encoders to VideoToolbox hardware encoders, and requests
# VideoToolbox decode for every input.
# Uses jellyfin-ffmpeg which has tonemapx natively — no filter remapping needed.
#
# Immich doesn't support 'videotoolbox' as an accel option, so this wrapper
# remaps software encoder requests to VideoToolbox hardware equivalents.

REAL_FFMPEG="/opt/homebrew/bin/ffmpeg"

# macOS ships no `timeout`, and a hung qlmanage would hold a thumbnail job open
# forever. Run the command, kill it if it outstays the limit.
_ql_timeout() {
    local secs=$1; shift
    "$@" &
    local pid=$!
    ( sleep "$secs"; kill -TERM "$pid" 2>/dev/null ) &
    local killer=$!
    wait "$pid" 2>/dev/null; local rc=$?
    kill "$killer" 2>/dev/null
    return $rc
}

# Immich's quality setting is a CRF number (0-51, lower is better).
# VideoToolbox ignores -crf, and reads -q:v on a 0-100 scale where higher is
# better, so the number has to be translated when an encoder is remapped.
# The slope comes from matching x264 veryfast against h264_videotoolbox over
# six clips and five quality metrics (SSIM, MS-SSIM, LPIPS, DISTS):
# q ~= 104 - 1.96*CRF. Bash has no floats, so scale by two and add half the
# divisor to round to nearest over the 0-51 range Immich offers. 10# keeps a
# leading zero from being read as octal.
_crf_to_quality() {
    local q=$(( ((51 - 10#$1) * 200 + 51) / 102 + 4 ))
    (( q < 1 )) && q=1
    (( q > 100 )) && q=100
    echo "$q"
}

# Used by the QuickLook fallback below to convert its PNG output to whatever
# format Immich asked for.
if [[ -n "${IMMICH_ACCELERATOR_VIPS:-}" ]]; then
    VIPS_BIN="$IMMICH_ACCELERATOR_VIPS"
elif [[ -x "/opt/homebrew/bin/vips" ]]; then
    VIPS_BIN="/opt/homebrew/bin/vips"
else
    VIPS_BIN="/usr/local/bin/vips"
fi

# Two switches, both on by default, both meaning "use the hardware".
#
# Hardware encoding is not a free win and the naming should not pretend it is:
# on an idle Mac the software encoder often finishes one file sooner, because
# Immich asks for preset ultrafast. What the hardware buys is the machine, using
# roughly one core where software uses every core it can reach, which is what
# matters when the worker is running several jobs and the ML engine at once.
# `immich-accelerator encode-compare` measures both on your own footage.
# Trimmed and lowercased before comparing, because the Python side does the
# same and the two must not disagree: " FALSE" read as off by the CLI and on
# by the wrapper means the settings screen and the actual encode differ.
# tr, not ${v:l} (zsh only) or ${v,,} (bash 4; macOS ships 3.2). Both expand
# to the string unchanged here, which would make this normalisation a no-op
# that still looks correct.
# Ends only, matching Python's str.strip(). Deleting interior whitespace made
# the two disagree on exactly the values this exists to keep aligned.
_norm() {
    local v="$1"
    v="${v#"${v%%[![:space:]]*}"}"
    v="${v%"${v##*[![:space:]]}"}"
    printf '%s' "$v" | tr '[:upper:]' '[:lower:]'
}
_off() { local v; v=$(_norm "$1"); [[ "$v" == "0" || "$v" == "false" || "$v" == "no" ]]; }
# Default-off counterpart, for switches that change output and so are only
# reached from the Hardware position or by being set by hand. Anything
# unrecognised stays off.
_on() { local v; v=$(_norm "$1"); [[ "$v" == "1" || "$v" == "true" || "$v" == "yes" ]]; }
HW_VIDEO=true
_off "${IMMICH_ACCEL_HW_VIDEO:-1}" && HW_VIDEO=false
HW_DECODE=true
_off "${IMMICH_ACCEL_HW_DECODE:-1}" && HW_DECODE=false
# AudioToolbox AAC. Off by default: measured a third less CPU than the software
# encoder and faster besides, but it is a different encoder, so the bytes differ
# from what Docker produces and that is only acceptable where it was asked for.
HW_AUDIO=false
_on "${IMMICH_ACCEL_HW_AUDIO:-0}" && HW_AUDIO=true
# HDR tone mapping on the GPU. Off by default for the same reason as audio:
# tonemap_videotoolbox is a different implementation from tonemapx, so the
# pixels differ from Docker's (SSIM 0.94 against tonemapx on an iPhone HLG
# clip). What it buys is the CPU: Immich's scale and tonemapx run in software,
# so every 4K frame comes back from the decoder to be filtered on the CPU even
# when decode and encode are on VideoToolbox. Measured on 5 s of 4K HLG: 11.1 s
# of CPU with tonemapx, 0.6 s with scale_vt and tonemap_videotoolbox.
HW_TONEMAP=false
_on "${IMMICH_ACCEL_HW_TONEMAP:-0}" && HW_TONEMAP=true

ARGS=("$@")
USE_HW_ENCODER=false
USE_HEVC=false
HAS_HEVC_TAG=false
HAS_GOP=false
VF_INDEX=-1
NEW_ARGS=()

for ((i=0; i<${#ARGS[@]}; i++)); do
    arg="${ARGS[$i]}"

    # Remap software encoders to VideoToolbox hardware encoders
    if [[ "$arg" == "-c:v" || "$arg" == "-vcodec" ]]; then
        next="${ARGS[$((i+1))]:-}"
        case "$next" in
            h264|libx264|libx264rgb)
                if [[ "$HW_VIDEO" != true ]]; then
                    NEW_ARGS+=("$arg" "$next"); ((i++)); continue
                fi
                NEW_ARGS+=("$arg" "h264_videotoolbox")
                ((i++))
                USE_HW_ENCODER=true
                continue
                ;;
            hevc|libx265)
                # Before the switch: the output is HEVC either way, and the
                # hvc1 tag below is about the container, not about which
                # encoder produced the stream.
                USE_HEVC=true
                if [[ "$HW_VIDEO" != true ]]; then
                    NEW_ARGS+=("$arg" "$next"); ((i++)); continue
                fi
                NEW_ARGS+=("$arg" "hevc_videotoolbox")
                ((i++))
                USE_HW_ENCODER=true
                continue
                ;;
        esac
    fi

    # Strip -preset for VideoToolbox (doesn't support CPU presets)
    if [[ "$arg" == "-preset" && "$USE_HW_ENCODER" == true ]]; then
        ((i++))
        continue
    fi

    # Translate the quality setting for VideoToolbox. Immich sends -crf N
    # (CQ mode Auto) or -q:v N (CQ mode CQP) carrying the same CRF-scale
    # number: -crf is ignored by these encoders, and -q:v is read on an
    # inverted scale. Both become a -q:v value that means what the CRF
    # setting asked for. Matched as prefixes so the stream-specific spellings
    # (-crf:v, -q:v:0) are translated too.
    #
    # USE_HW_ENCODER, not USE_HW: this arrived alongside the rename in #153,
    # and the two merge without a git conflict, so the old name would simply
    # never be true and the translation would silently stop happening.
    if [[ ( "$arg" == -crf* || "$arg" == -q:v* ) && "$USE_HW_ENCODER" == true ]]; then
        next="${ARGS[$((i+1))]:-}"
        if [[ "$next" =~ ^[0-9]+$ ]]; then
            NEW_ARGS+=("-q:v" "$(_crf_to_quality "$next")")
            ((i++))
            continue
        fi
    fi

    # Remap the audio encoder to AudioToolbox. Same codec and same container,
    # so nothing downstream changes shape; only the encoder differs. Left alone
    # for `copy`, which is not an encode at all.
    if [[ "$HW_AUDIO" == true && ( "$arg" == "-c:a" || "$arg" == "-acodec" ) ]]; then
        next="${ARGS[$((i+1))]:-}"
        if [[ "$next" == "aac" ]]; then
            NEW_ARGS+=("$arg" "aac_at")
            ((i++))
            continue
        fi
    fi

    # Track if -tag:v is already specified (including stream-specific -tag:v:0 etc.)
    [[ "$arg" == -tag:v* ]] && HAS_HEVC_TAG=true
    [[ "$arg" == "-g" || "$arg" == -g:v* ]] && HAS_GOP=true
    # Where the video filter's value will land in NEW_ARGS, for the tone
    # mapping rewrite below.
    [[ "$arg" == "-vf" ]] && VF_INDEX=$(( ${#NEW_ARGS[@]} + 1 ))

    NEW_ARGS+=("$arg")
done


# Immich only sends -g when a GOP size is set. Left out, libx264 and libx265
# fall back to their own keyint of 250, but the VideoToolbox encoders have no
# default of their own and get ffmpeg's generic 12: a keyframe every 12 frames.
# Measured on three 1440p phone clips, that made the files 15-23% bigger than
# -g 250 at the same SSIM. Give them the number the software encoders use.
if [[ "$USE_HW_ENCODER" == true && "$HAS_GOP" == false ]]; then
    len=${#NEW_ARGS[@]}
    LAST="${NEW_ARGS[$((len-1))]}"
    NEW_ARGS=("${NEW_ARGS[@]:0:$((len-1))}" "-g" "250" "$LAST")
fi

# Ensure HEVC output uses hvc1 tag (Apple-compatible).
# hev1 (ffmpeg default) stores parameter sets in-band — Apple's
# decoder rejects it. Immich usually passes -tag:v hvc1 itself,
# but if it's absent we inject it before the output filename.
if [[ "$USE_HEVC" == true && "$HAS_HEVC_TAG" == false ]]; then
    len=${#NEW_ARGS[@]}
    LAST="${NEW_ARGS[$((len-1))]}"
    NEW_ARGS=("${NEW_ARGS[@]:0:$((len-1))}" "-tag:v" "hvc1" "$LAST")
fi

# Move Immich's HDR filter chain onto the GPU. Only for a full transcode that
# is already decoding and encoding on VideoToolbox, because the frames have to
# stay in VideoToolbox memory from decoder to encoder for this to help.
# Thumbnails are left alone: they send no -c:v, and a single frame gains
# nothing.
#
# Immich's software chain is one of exactly two shapes:
#   scale=N:-2,tonemapx=...   or   scale=-2:N,tonemapx=...
#   tonemapx=...
# Anything else is passed through untouched.
#
# scale_vt takes neither -2 nor autorotation. VideoToolbox frames skip
# ffmpeg's autorotate, so the frame is in stored orientation and the rotation
# stays as a display flag on the output, which is how the source carries it.
# Immich's N is always the shorter side (getScaling picks the side by
# orientation), so scale the stored frame's shorter side to N and compute the
# other to the nearest even number, which is what -2 means (scale_eval.c
# rounds N*iw/ih/2 to nearest, then doubles it).
#
# tonemap_videotoolbox accepts every option Immich gives tonemapx (tonemap,
# desat, p, t, m, r, peak, format) under the same names. Only the pixel format
# changes: the GPU filter writes nv12, the 8-bit 4:2:0 layout VideoToolbox
# uses, where tonemapx writes yuv420p.
GPU_TONEMAP=false
CPU_ARGS=("${NEW_ARGS[@]}")
if [[ "$HW_TONEMAP" == true && "$HW_DECODE" == true && "$USE_HW_ENCODER" == true \
      && $VF_INDEX -ge 0 && $VF_INDEX -lt ${#NEW_ARGS[@]} ]]; then
    VF="${NEW_ARGS[$VF_INDEX]}"
    if [[ "$VF" =~ ^(scale=(-2:([0-9]+)|([0-9]+):-2),)?tonemapx=([^,]*):format=yuv420p$ ]]; then
        N="${BASH_REMATCH[3]}${BASH_REMATCH[4]}"
        TM="tonemap_videotoolbox=${BASH_REMATCH[5]}:format=nv12"
        if [[ -n "$N" ]]; then
            SHORT="if(lt(iw\\,ih)\\,$N\\,round($N*iw/ih/2)*2)"
            LONG="if(lt(iw\\,ih)\\,round($N*ih/iw/2)*2\\,$N)"
            NEW_ARGS[$VF_INDEX]="scale_vt=w='$SHORT':h='$LONG',$TM"
        else
            NEW_ARGS[$VF_INDEX]="$TM"
        fi
        GPU_TONEMAP=true
    fi
fi

# Decode with VideoToolbox on every call, not only the ones that remapped an
# encoder. Immich sends no -c:v at all for thumbnail and preview jobs, so
# tying hardware decode to the encoder remap left those decoding in software.
# -hwaccel is a hint: ffmpeg falls back to the software decoder for anything
# VideoToolbox will not take.
#
# Switchable because it is the one part of the wrapper that changes output:
# hardware decode hands back 10-bit frames as p010le where software decode
# gives yuv420p10le, so a thumbnail from a 10-bit source is not byte-identical
# to Docker's (measured at 55.3 dB PSNR). 8-bit sources are unaffected. Anyone
# who wants Docker's exact bytes needs a way to say so.
if [[ "$HW_DECODE" == true ]]; then
    RUN_ARGS=(-hwaccel videotoolbox "${NEW_ARGS[@]}")
    CPU_RUN_ARGS=(-hwaccel videotoolbox "${CPU_ARGS[@]}")
else
    RUN_ARGS=("${NEW_ARGS[@]}")
fi
# The GPU filters need the decoded frames left in VideoToolbox memory.
[[ "$GPU_TONEMAP" == true ]] && RUN_ARGS=(-hwaccel_output_format videotoolbox_vld "${RUN_ARGS[@]}")

# Run ffmpeg with stderr captured, so the fallback below can tell a decoder
# rejection (what it is for) from a broken file or bad arguments (what it must
# not paper over). The wrapper is the parent rather than exec'ing, because it
# has work to do afterwards; forward the usual signals so killing the wrapper
# still kills ffmpeg instead of orphaning it.
# Explicit X's: BSD mktemp accepts a bare -t template, GNU requires them,
# and the wrapper's tests run on Linux in CI even though it only ever
# executes on macOS.
FF_ERR=$(mktemp "${TMPDIR:-/tmp}/immich-ffmpeg-err.XXXXXX")
cleanup() { rm -f "$FF_ERR"; [[ -n "${QL_DIR:-}" ]] && rm -rf "$QL_DIR"; }
trap cleanup EXIT
"$REAL_FFMPEG" "${RUN_ARGS[@]}" 2> >(tee "$FF_ERR" >&2) &
FF_PID=$!
trap 'kill -TERM "$FF_PID" 2>/dev/null' TERM INT
wait "$FF_PID"
STATUS=$?
trap - TERM INT
[[ $STATUS -eq 0 ]] && exit 0

# A source VideoToolbox decodes but the Metal filters refuse still gets
# transcoded: run Immich's own chain once before reporting the failure.
# Not after a signal (status above 128), which means the job was cancelled.
if [[ "$GPU_TONEMAP" == true && $STATUS -lt 128 ]]; then
    echo "[immich-accelerator] GPU tone mapping failed; retrying with tonemapx" >&2
    "$REAL_FFMPEG" "${CPU_RUN_ARGS[@]}" 2> >(tee "$FF_ERR" >&2) &
    FF_PID=$!
    trap 'kill -TERM "$FF_PID" 2>/dev/null' TERM INT
    wait "$FF_PID"
    STATUS=$?
    trap - TERM INT
    [[ $STATUS -eq 0 ]] && exit 0
fi

# ffmpeg's HEVC decoder can hard-reject a stream that macOS's AVFoundation
# decodes fine (seen on real HDR10 phone clips; a stock Homebrew ffmpeg build
# fails identically, so this isn't jellyfin-ffmpeg-specific). Only retry via
# QuickLook for a single-frame thumbnail (`-frames:v 1`): a full transcode has
# no single frame for QuickLook to hand back.
IS_SINGLE_FRAME=false
INPUT=""
for ((i=0; i<${#ARGS[@]}; i++)); do
    if [[ "${ARGS[$i]}" == "-frames:v" && "${ARGS[$((i+1))]:-}" == "1" ]]; then
        IS_SINGLE_FRAME=true
    fi
    if [[ "${ARGS[$i]}" == "-i" ]]; then
        INPUT="${ARGS[$((i+1))]:-}"
    fi
done
OUTPUT="${ARGS[${#ARGS[@]}-1]}"

# Only a decode failure. Falling back on ANY non-zero exit meant a truncated
# upload, a seek past the end, or a file ffmpeg cannot demux still produced a
# poster frame from container metadata and exited 0, so Immich recorded a
# corrupt asset as successfully thumbnailed and nobody ever found out.
DECODE_REJECTED=false
if grep -qiE "(error while decoding|failed to open codec|no frame|invalid data found|decoder.*(not found|failed)|hevc.*(error|unsupported))" "$FF_ERR" 2>/dev/null; then
    DECODE_REJECTED=true
fi

if [[ "$IS_SINGLE_FRAME" == true && "$DECODE_REJECTED" == true && -n "$INPUT" \
      && ( "$OUTPUT" == *.jpg || "$OUTPUT" == *.jpeg || "$OUTPUT" == *.png || "$OUTPUT" == *.webp ) ]]; then
    QL_DIR=$(mktemp -d)
    # Immich's own `scale=W:H` filter carries the target; one side is -2,
    # meaning "preserve aspect ratio", so take whichever side is positive.
    SCALE_ARG=$(printf '%s\n' "${ARGS[@]}" | grep -o 'scale=[0-9-]*:[0-9-]*' | head -1)
    QL_SIZE=$(echo "$SCALE_ARG" | grep -oE '[0-9]+' | sort -rn | head -1)
    [[ -z "$QL_SIZE" ]] && QL_SIZE=1080
    # Which side that number refers to matters: qlmanage -s fits the frame in
    # an N-by-N box, so asking for 1440 on a landscape clip returns 1440 wide,
    # not 1440 tall. Measured on a real video: -s 1440 gave 960x720. Ask
    # QuickLook for something generous and let vips do the actual resize to
    # the dimension Immich asked for, or every fallback thumbnail is smaller
    # than requested and permanently so, because Immich records success.
    SCALE_W=${SCALE_ARG#scale=}; SCALE_W=${SCALE_W%%:*}
    SCALE_H=${SCALE_ARG##*:}
    # qlmanage needs a WindowServer session and can hang without one, so cap
    # it: a thumbnail job that never returns is worse than one that fails.
    if command -v qlmanage >/dev/null 2>&1 \
       && _ql_timeout 30 qlmanage -t -s $((QL_SIZE * 2)) -o "$QL_DIR" "$INPUT" >/dev/null 2>&1; then
        QL_RESULT=$(find "$QL_DIR" -type f \( -iname "*.png" -o -iname "*.jpg" -o -iname "*.jpeg" \) -print -quit)
        if [[ -n "$QL_RESULT" ]]; then
            # vips, not sips: sips cannot write webp, which this install uses.
            # `vips thumbnail in out WIDTH [--height H]` takes the width as a
            # required positional and fits the image inside WIDTH x H, so which
            # side binds is chosen by making the other one unreachable.
            if [[ "$SCALE_H" =~ ^[0-9]+$ ]]; then
                # Immich asked for a height; the width was -2, "whatever keeps
                # the aspect ratio". A width no thumbnail will ever reach lets
                # the height bind and the source's own shape pick the width.
                # Measured: a 1920x1080 source at --height 250 gives 444x250,
                # a 1080x1920 source gives 141x250.
                RESIZE=(999999 --height "$SCALE_H")
            else
                RESIZE=("${SCALE_W:-$QL_SIZE}")
            fi
            # The whole array. An earlier version sliced it to ":1:1", which
            # passed the number without its flag, so vips read a requested
            # height as the positional width and a 1440-tall preview came back
            # 1440 wide. Immich records that as a success, so the wrong size is
            # permanent until the asset is reprocessed. Noted alongside
            # #166, which is about what the position claims, not this.
            if "$VIPS_BIN" thumbnail "$QL_RESULT" "$OUTPUT" "${RESIZE[@]}" >/dev/null 2>&1 \
               || "$VIPS_BIN" copy "$QL_RESULT" "$OUTPUT" >/dev/null 2>&1; then
                echo "[immich-accelerator] ffmpeg couldn't decode $INPUT for a thumbnail; QuickLook/AVFoundation produced one instead" >&2
                exit 0
            fi
        fi
    fi
fi

exit "$STATUS"
