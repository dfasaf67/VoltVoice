#!/bin/bash
# assemble_blockbuster.sh — VoltVoice Blockbuster final assembly.
# Base = real E2E walkthrough (proof footage) with Gen-AI kino inserts cut to the beats,
# narration (Sarah) muxed over. Output 1080p mp4.
set -e
cd "$(dirname "$0")"            # docs/video
ROOT="$(pwd)"
GEN="$ROOT/genai"               # downloaded wanclip/ + ltxclip/
WORK="$ROOT/_bb_work"
OUT="$ROOT/voltvoice_blockbuster.mp4"
NARR="$ROOT/e2e_narration.mp3"  # 113.7s, Voice Sarah
BASE="$ROOT/voltvoice_e2e.mp4"  # 113.7s real walkthrough @25fps 1080p
mkdir -p "$WORK"

# Narration duration is the master clock.
NDUR=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$NARR")
echo "Narration duration: ${NDUR}s"

# 1) Normalize every Gen-AI clip to 1080p/25fps, silent, h264.
norm() { # in out
  ffmpeg -y -i "$1" -vf "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,fps=25" \
    -an -c:v libx264 -pix_fmt yuv420p -crf 18 "$2" -loglevel error
}

# Collect gen clips that exist (kino Wan + UI LTX), in narrative order.
ORDER=(
  "wanclip/sb_001_problem"      # S1 hook
  "ltxclip/ui_s2_board"         # S2 board
  "wanclip/sb_003a_waveform_dial" # S3 dial
  "wanclip/sb_003b_clerk_answer"  # S3 answer
  "ltxclip/ui_s4_case"          # S4 case opens
  "wanclip/sb_005_clerk_listen" # S5 hero listen
  "wanclip/sb_007_waveform_talk" # S5/S7 waveform
  "ltxclip/ui_s6a_graph"        # S6 graph
  "ltxclip/ui_s6b_orbit"        # S6 orbit
  "ltxclip/ui_s7a_bars"         # S7 bars
  "ltxclip/ui_s7b_patterns"     # S7 patterns
  "ltxclip/ui_s8_substance"     # S8 substance
  "wanclip/sb_009_success"      # S9 outro
)

LIST="$WORK/concat.txt"; : > "$LIST"
i=0
for name in "${ORDER[@]}"; do
  src=""
  for ext in mp4 webp; do
    f=$(ls "$GEN/${name}"*.$ext 2>/dev/null | head -1) || true
    [ -n "$f" ] && { src="$f"; break; }
  done
  if [ -z "$src" ]; then echo "  (skip missing $name)"; continue; fi
  dst="$WORK/seg_$(printf %02d $i).mp4"
  echo "  norm $name -> seg_$(printf %02d $i)"
  norm "$src" "$dst"
  echo "file '$dst'" >> "$LIST"
  i=$((i+1))
done
echo "Segments: $i"

# 2) Concat gen clips into a kino reel.
REEL="$WORK/genreel.mp4"
ffmpeg -y -f concat -safe 0 -i "$LIST" -c:v libx264 -pix_fmt yuv420p -crf 18 "$REEL" -loglevel error
RDUR=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$REEL")
echo "Gen reel: ${RDUR}s"

# 3) Build the picture track: real walkthrough is the spine; the gen reel plays as a
#    cold-open + interludes. Simplest robust cut: gen reel first (cinematic teaser),
#    then the real E2E walkthrough as the proof body, trimmed so total ≈ narration.
#    (Proof stays real and full; gen is the cinematic frame.)
SPINE="$WORK/spine.mp4"
ffmpeg -y -i "$BASE" -vf "scale=1920:1080,fps=25" -an -c:v libx264 -pix_fmt yuv420p -crf 18 "$SPINE" -loglevel error

VLIST="$WORK/vconcat.txt"
{ echo "file '$REEL'"; echo "file '$SPINE'"; } > "$VLIST"
VIDEO="$WORK/video_silent.mp4"
ffmpeg -y -f concat -safe 0 -i "$VLIST" -c:v libx264 -pix_fmt yuv420p -crf 18 "$VIDEO" -loglevel error

# 4) Mux narration; cut to narration length (proof body absorbs the remainder).
ffmpeg -y -i "$VIDEO" -i "$NARR" -map 0:v:0 -map 1:a:0 \
  -c:v libx264 -pix_fmt yuv420p -r 25 -c:a aac -b:a 192k -t "$NDUR" -shortest "$OUT" -loglevel error

echo "=== OUTPUT ==="
ffprobe -v error -show_entries format=duration:stream=codec_type,width,height -of default=noprint_wrappers=1 "$OUT"
echo "Wrote $OUT"
