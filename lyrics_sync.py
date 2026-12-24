#!/usr/bin/env python3
"""Align a lyric .txt file to a song and burn synced karaoke captions into a video.

The .txt parser understands the section format used in this project, e.g.:

    [Verse-1]
    line one
    line two

    structure:
    [Intro]
    [Verse-1]
    [Chorus]

Repeated sections in the structure list are expanded automatically.

Project layout (auto-discovered when using --song):

    songs/<song>/<song>.txt, <song>.wav, footage/<song> - Compose.mp4
    songs/<song>/exports/mobile/<song> - lyrics.mp4   (output)

Examples:

    python3 scripts/lyrics_sync.py --song "espacio tiempo (2am)"
    python3 scripts/lyrics_sync.py sm_content/video.mp4 lyrics/song.txt
"""

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path

from media import (  # noqa: F401 (find_ffmpeg is re-exported for the other modules)
    decode_mono,
    find_ffmpeg,
)
from media import duration as media_duration

PROJECT_ROOT = Path(os.environ.get("LYRICS_PROJECT_ROOT", Path(__file__).resolve().parent.parent))
LYRICS_DIR = PROJECT_ROOT / "lyrics"
AUDIO_DIR = PROJECT_ROOT / "wav_files"
VIDEO_DIR = PROJECT_ROOT / "sm_content"


@dataclass
class CaptionStyle:
    font_name: str = "Helvetica"
    font_size: int = 48
    primary_color: str = "#FFFF00"      # Sung / active fill (yellow)
    secondary_color: str = "#FFFFFF"    # Unsung fill (white)
    outline_color: str = "#000000"      # Outline border (black)
    back_color: str = "#80000000"       # Shadow / back box (&H80000000)
    bold: bool = True
    italic: bool = False
    outline: float = 4.0
    shadow: float = 2.0
    alignment: int = 2                  # Numpad alignment (2 = bottom-center)
    margin_l: int = 70
    margin_r: int = 70
    margin_v: int = 760                 # Vertical margin (bottom offset)
    box_width: int | None = None        # Subtitle column width in script pixels (e.g. 700)
    pos_x: float | None = None          # Absolute script-pixel X override
    pos_y: float | None = None          # Absolute script-pixel Y override
    fade_in_ms: int = 150
    fade_out_ms: int = 250
    karaoke: bool = True
    karaoke_tag: str = "kf"             # 'kf' (sweep), 'k' (jump), 'ko' (outline)
    blur: float = 0.0
    pop_scale: float = 0.0              # Pop scale percentage (e.g. 15 for 115%)
    letter_spacing: int = 0             # Letter spacing in pixels (\fsp)
    lowercase: bool = True              # Grotesque emo aesthetic (all lowercase)
    text_opacity: float = 0.88          # Opacity (0.0 to 1.0; 0.88 = never 100% solid)
    opacity_trailing: bool = True       # Uneven trailing dissolve
    time_offset: float = 0.0            # Seconds added to every line/word time (+ = later)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "CaptionStyle":
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


def hex_to_ass_color(color_str: str, default_alpha: int = 0) -> str:
    """Convert #RGB, #RRGGBB, #RRGGBBAA, or &H... to ASS &HAABBGGRR."""
    s = color_str.strip()
    if s.startswith("&H") or s.startswith("&h"):
        return s
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        a = default_alpha
    elif len(s) == 8:
        r, g, b, a = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), int(s[6:8], 16)
    else:
        return "&H00FFFFFF"
    return f"&H{a:02X}{b:02X}{g:02X}{r:02X}"


def put_ffmpeg_on_path() -> str:
    """stable-ts calls the literal command 'ffmpeg', so expose a symlink named ffmpeg."""
    ffmpeg = find_ffmpeg()
    bin_dir = Path(tempfile.mkdtemp(prefix="lyrics_sync_bin_"))
    for name in ("ffmpeg", "ffprobe"):
        link = bin_dir / name
        if not link.exists():
            link.symlink_to(ffmpeg)
    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    return ffmpeg


def clean_line(line: str) -> str:
    line = line.split("\t", 1)[0]
    line = line.replace("[B]", " ")
    line = re.sub(r"\s+\d+\s*$", "", line)
    line = re.sub(r"\s+\d+\s*\([^)]*\)\s*$", "", line)
    line = re.sub(r"\s+([,.;:!?])", r"\1", line)
    line = re.sub(r"\s+", " ", line).strip()
    return line


def normalise_section(name: str) -> str:
    return name.strip().lower().replace("_", "-").replace(" ", "-")


def normalise_name(name: str) -> str:
    name = Path(name).name
    name = unicodedata.normalize("NFKD", name)
    name = "".join(ch for ch in name if not unicodedata.combining(ch))
    name = name.lower()
    name = re.sub(r"\.(mp4|mov|m4v|wav|mp3|txt|ass|json)$", "", name)
    name = re.sub(r"[^a-z0-9]+", " ", name)
    return re.sub(r"\s+", " ", name).strip()


# File-name markers for outputs, which must never be picked as source material:
# rendered lyric videos ("<song> - lyrics.mp4") and promo snippets ("<song> - snippet ....mp4").
NON_SOURCE_MARKERS = (" - lyrics", "_lyrics", " - snippet", "_snippet", ".part.")


def find_closest(directory: Path, name: str, suffixes: set[str], exclude: tuple[str, ...] = ()) -> Path | None:
    if not directory.is_dir():
        return None
    target = normalise_name(name)
    if not target:
        return None

    scored = []
    for path in directory.iterdir():
        if not path.is_file() or path.suffix.lower() not in suffixes:
            continue
        if any(part in path.name.lower() for part in exclude):
            continue
        candidate = normalise_name(path.stem)
        score = difflib.SequenceMatcher(None, target, candidate).ratio()
        if candidate == target:
            score = 1.0
        elif candidate.startswith(target) or target.startswith(candidate):
            score = max(score, 0.9)
        scored.append((score, path))

    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    best_score, best_path = scored[0]
    return best_path if best_score >= 0.75 else None


def has_audio(video: Path) -> bool:
    try:
        import av

        with av.open(str(video)) as container:
            return bool(container.streams.audio)
    except Exception:
        return True


def parse_lyrics(path: Path) -> list[str]:
    raw = path.read_text(encoding="utf-8")
    parts = re.split(r"(?im)^\s*structure\s*:?\s*$", raw, maxsplit=1)
    body, order_text = parts[0], parts[1] if len(parts) > 1 else ""

    sections: dict[str, list[str]] = {}
    current = None
    if not re.search(r"(?m)^\s*\[[^\]]+\]\s*$", body):
        # "just the lyrics": no [Section] headers at all, so every line is a lyric line
        current = "lyrics"
        sections[current] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        header = re.fullmatch(r"\[([^\]]+)\]", line)
        if header:
            current = normalise_section(header.group(1))
            sections.setdefault(current, [])
            continue
        if current is None or current in {"title", "tittle"}:
            continue
        cleaned = clean_line(line)
        if cleaned:
            sections[current].append(cleaned)

    order = [normalise_section(x) for x in re.findall(r"\[([^\]]+)\]", order_text)]
    if not order:
        order = [name for name in sections if name not in {"title", "tittle"}]

    lines: list[str] = []
    for name in order:
        lines.extend(sections.get(name, []))
    if not lines:
        raise ValueError(f"No lyric lines found in {path}")
    return lines


def group_words_by_line(result, lines: list[str]):
    words = [w for w in result.all_words() if w.word.strip()]
    expected = sum(len(line.split()) for line in lines)
    if len(words) != expected:
        raise ValueError(
            f"Alignment produced {len(words)} words but the lyrics contain {expected}. "
            "Check the .txt formatting or try a larger Whisper model."
        )

    grouped = []
    index = 0
    for line in lines:
        count = len(line.split())
        chunk = words[index:index + count]
        grouped.append(
            {
                "text": line,
                "start": float(chunk[0].start),
                "end": float(chunk[-1].end),
                "words": [
                    {"text": w.word.strip(), "start": float(w.start), "end": float(w.end)}
                    for w in chunk
                ],
            }
        )
        index += count
    return grouped


MIN_LINE_SECONDS = 0.1


def _distribute_words(tokens: list[str], start: float, end: float) -> list[dict]:
    """Spread tokens contiguously over [start, end], weighted by character length."""
    weights = [max(len(t), 1) for t in tokens]
    total = float(sum(weights))
    span = end - start
    words = []
    cursor = start
    for i, (tok, weight) in enumerate(zip(tokens, weights)):
        word_end = end if i == len(tokens) - 1 else cursor + span * weight / total
        words.append({"text": tok, "start": round(cursor, 3), "end": round(word_end, 3)})
        cursor = word_end
    return words


def _clean_words(raw) -> list[dict]:
    """Keep only well-formed words ({text,start,end} with numeric times)."""
    cleaned = []
    for w in raw if isinstance(raw, list) else []:
        try:
            text = str(w["text"]).strip()
            start, end = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if text:
            cleaned.append({"text": text, "start": start, "end": max(end, start)})
    return cleaned


def normalise_timings(segments) -> list[dict]:
    """Validate and repair user-edited line timings.

    Input/output schema matches the alignment cache: a list of
    ``{"text", "start", "end", "words": [{"text", "start", "end"}]}``.

    - lines with empty text are dropped; text whitespace is collapsed;
    - lines are sorted by start, each line is at least MIN_LINE_SECONDS long, its end is
      clamped to the next line's start, and any remaining overlap is resolved by pushing
      later lines forward;
    - karaoke words follow the (possibly edited) text: unchanged word count keeps the word
      timings (rescaled if the line window moved), a different count redistributes the
      words evenly (by length) across the line window.

    Raises ValueError for malformed input.
    """
    if not isinstance(segments, list):
        raise ValueError("timings must be a list of line objects")

    lines = []
    for i, seg in enumerate(segments):
        if not isinstance(seg, dict):
            raise ValueError(f"line {i + 1}: expected an object")
        try:
            start, end = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"line {i + 1}: start and end must be numbers") from None
        if start != start or end != end or abs(start) == float("inf") or abs(end) == float("inf"):
            raise ValueError(f"line {i + 1}: start and end must be finite")
        text = " ".join(str(seg.get("text", "")).split())
        if not text:
            continue
        lines.append({"text": text, "start": max(0.0, start), "end": end,
                      "words": _clean_words(seg.get("words"))})

    lines.sort(key=lambda line: (line["start"], line["end"]))

    # Pass 1: minimum length, end clamped to the next line's start.
    for i, line in enumerate(lines):
        line["end"] = max(line["end"], line["start"] + MIN_LINE_SECONDS)
        if i + 1 < len(lines) and line["end"] > lines[i + 1]["start"]:
            line["end"] = max(lines[i + 1]["start"], line["start"] + MIN_LINE_SECONDS)
    # Pass 2: resolve remaining overlap (lines closer than MIN_LINE_SECONDS) by pushing forward.
    prev_end = 0.0
    for line in lines:
        if line["start"] < prev_end:
            line["start"] = prev_end
        line["end"] = max(line["end"], line["start"] + MIN_LINE_SECONDS)
        prev_end = line["end"]

    for line in lines:
        start, end = line["start"], line["end"]
        tokens = line["text"].split()
        old = line["words"]
        if len(old) == len(tokens):
            old_start, old_end = old[0]["start"], max(w["end"] for w in old)
            if old_end - old_start > 1e-6:
                scale = (end - start) / (old_end - old_start)
                words = [
                    {
                        "text": tok,
                        "start": round(start + (w["start"] - old_start) * scale, 3),
                        "end": round(start + (w["end"] - old_start) * scale, 3),
                    }
                    for tok, w in zip(tokens, old)
                ]
            else:
                words = _distribute_words(tokens, start, end)
        else:
            words = _distribute_words(tokens, start, end)
        # Final guard: words stay inside the line and never run backwards.
        cursor = start
        for w in words:
            w["start"] = min(max(w["start"], cursor), end)
            w["end"] = min(max(w["end"], w["start"]), end)
            cursor = w["start"]
        line["words"] = words
        line["start"], line["end"] = round(start, 3), round(end, 3)
    return lines


def whisper_audio(audio: Path):
    """The sound as 16 kHz mono samples, decoded here. Handing Whisper the path makes stable-ts stream it through
    a background ffmpeg it does not always stop (one was left running per long alignment); samples need none."""
    from media import decode_mono

    try:
        return decode_mono(Path(audio), 16000)
    except RuntimeError:
        return str(audio)  # let Whisper try its own way and report what is wrong


def align_lyrics(audio: Path, lines: list[str], model_size: str, language: str):
    put_ffmpeg_on_path()
    try:
        import stable_whisper
    except ImportError:
        sys.exit("stable-ts is not installed. Run: pip install stable-ts faster-whisper")

    model = stable_whisper.load_faster_whisper(model_size)
    result = model.align(whisper_audio(audio), "\n".join(lines), language=language)
    if result is None:
        raise RuntimeError("Whisper alignment failed. Try a larger model (e.g. --model medium).")
    return group_words_by_line(result, lines)


def lines_from_result(result) -> list[dict]:
    """Timings (same shape as ``group_words_by_line``) from a Whisper result's own segments: one line per segment."""
    lines = []
    for seg in result.segments:
        words = [{"text": w.word.strip(), "start": float(w.start), "end": float(w.end)}
                 for w in seg.words if w.word.strip()]
        if not words:
            continue
        lines.append({"text": " ".join(w["text"] for w in words), "start": words[0]["start"],
                      "end": words[-1]["end"], "words": words})
    return lines


def transcribe_lyrics(audio: Path, model_size: str, language: str | None):
    """No lyrics given: let Whisper listen and write them. ``language`` None or "auto" = detect it. Returns timings."""
    put_ffmpeg_on_path()
    try:
        import stable_whisper
    except ImportError:
        sys.exit("stable-ts is not installed. Run: pip install stable-ts faster-whisper")

    model = stable_whisper.load_faster_whisper(model_size)
    kwargs = {} if not language or language == "auto" else {"language": language}
    result = model.transcribe(whisper_audio(audio), word_timestamps=True, **kwargs)
    lines = lines_from_result(result) if result is not None else []
    if not lines:
        raise RuntimeError("Whisper heard no words in this audio. Add the lyrics (Songs tab) so it can align them.")
    return lines


def ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


MIN_FIT_SCALE = 0.6      # a line is never shrunk below this fraction of the font size to keep a word whole
MIN_SIDE_MARGIN = 30     # narrowest side margin (script px) a line may be widened to
FIT_SAFETY = 1.03        # measured widths are padded by this much (renderer/font differences)
_MEASURE_REF_SIZE = 100


def shift_timings(lines, offset: float):
    """Copies of ``lines`` moved by ``offset`` seconds; nothing starts before 0, lines that end up
    entirely before 0 are dropped. The input is not modified."""
    if not offset:
        return lines

    def mv(t):
        return max(0.0, t + offset)

    shifted = []
    for line in lines:
        if line["end"] + offset <= 0:
            continue
        new = dict(line, start=mv(line["start"]), end=mv(line["end"]))
        new["words"] = [dict(w, start=mv(w["start"]), end=mv(w["end"])) for w in line.get("words", [])]
        shifted.append(new)
    return shifted


@lru_cache(maxsize=32)
def _reference_font(name: str, bold: bool, italic: bool):
    """A PIL font for ``name`` found through fontconfig, or None when it can't be resolved."""
    try:
        from PIL import ImageFont

        spec = name + (":bold" if bold else "") + (":italic" if italic else "")
        out = subprocess.run(
            ["fc-match", "-f", "%{file}\n%{index}", spec], capture_output=True, text=True, timeout=5
        ).stdout.split("\n")
        if not out or not out[0].strip():
            return None
        index = int(out[1]) & 0xFFFF if len(out) > 1 and out[1].strip().isdigit() else 0
        return ImageFont.truetype(out[0].strip(), _MEASURE_REF_SIZE, index=index)
    except Exception:
        return None


def make_measurer(st: CaptionStyle):
    """``measure(text, font_size) -> width in script px``. Uses the real font when fontconfig and
    Pillow can find it, otherwise an average-glyph-width estimate (slightly pessimistic)."""
    font = _reference_font(st.font_name, st.bold, st.italic)

    def measure(text: str, size: float) -> float:
        if font is not None:
            width = font.getlength(text) * size / _MEASURE_REF_SIZE
        else:
            width = len(text) * size * (0.6 if st.bold else 0.55)
        return width + st.letter_spacing * len(text)

    return measure


def split_word(word: str, size: float, max_width: float, measure) -> list[str]:
    """Break ``word`` into chunks that each fit ``max_width``; every chunk but the last ends in '-'."""
    chunks = []
    rest = word
    while len(rest) > 2 and measure(rest, size) > max_width:
        n = len(rest) - 1
        while n > 1 and measure(rest[:n] + "-", size) > max_width:
            n -= 1
        chunks.append(rest[:n] + "-")
        rest = rest[n:]
    chunks.append(rest)
    return chunks


def plan_line_fit(words, font_size, width, margin_l, margin_r, measure) -> dict:
    """Keep every word of a line whole instead of letting the renderer cut it mid-word.

    A word is only cut when it is wider than the text column. In order of preference this
    1) widens the column for that line (down to ``MIN_SIDE_MARGIN``), 2) shrinks the font (down to
    ``MIN_FIT_SCALE``), 3) as a last resort splits the word with a trailing '-'.

    Returns ``{"margins": (l, r) | None, "font_size": int | None, "chunks": {word index: [str, ...]}}``;
    empty/None values mean "leave the line alone".
    """
    plan = {"margins": None, "font_size": None, "chunks": {}}
    widths = [measure(w, font_size) * FIT_SAFETY for w in words]
    widest = max(widths, default=0.0)
    if widest <= width - margin_l - margin_r:
        return plan

    max_avail = width - 2 * MIN_SIDE_MARGIN
    if widest <= max_avail:  # 1) widen
        side = max(MIN_SIDE_MARGIN, int((width - widest) // 2))
        plan["margins"] = (min(margin_l, side), min(margin_r, side))
        return plan

    plan["margins"] = (MIN_SIDE_MARGIN, MIN_SIDE_MARGIN)
    scale = max_avail / widest
    if scale >= MIN_FIT_SCALE:  # 2) shrink
        plan["font_size"] = max(1, int(font_size * scale * 0.98))
        return plan

    for i, (word, w) in enumerate(zip(words, widths)):  # 3) hyphenate what still can't fit
        if w > max_avail:
            plan["chunks"][i] = split_word(word, font_size, max_avail / FIT_SAFETY, measure)
    return plan


def build_ass(
    lines,
    duration: float,
    width: int = 1080,
    height: int = 1920,
    font: str | None = None,
    fontsize: int | None = None,
    margin_v: int | None = None,
    style: CaptionStyle | None = None,
) -> str:
    # Resolve style with backward-compatible parameter overrides
    st = CaptionStyle() if style is None else CaptionStyle(**style.to_dict())
    if font is not None:
        st.font_name = font
    if fontsize is not None:
        st.font_size = fontsize
    if margin_v is not None:
        st.margin_v = margin_v

    lines = shift_timings(lines, st.time_offset)
    measure = make_measurer(st)

    # First pass: decide how long each line stays on screen.
    events = []
    for i, line in enumerate(lines):
        start = max(0.0, line["start"] - 0.15)
        if events:
            start = max(start, events[-1]["end"] + 0.01)
        next_start = lines[i + 1]["start"] if i + 1 < len(lines) else duration
        end = min(next_start - 0.03, line["end"] + 1.5)
        if i + 1 == len(lines):
            end = min(duration, line["end"] + 2.0)
        if end <= start:
            end = start + 0.5
        events.append({"start": start, "end": end, "line": line})

    # Calculate horizontal margins
    margin_l = st.margin_l
    margin_r = st.margin_r
    if st.box_width is not None and st.box_width > 0:
        side = max(10, (width - int(st.box_width)) // 2)
        margin_l = side
        margin_r = side

    alpha_val = int(round((1.0 - max(0.05, min(1.0, st.text_opacity))) * 255))
    pri_col = hex_to_ass_color(st.primary_color, default_alpha=alpha_val)
    sec_col = hex_to_ass_color(st.secondary_color, default_alpha=alpha_val)
    out_col = hex_to_ass_color(st.outline_color, default_alpha=0)
    bak_col = hex_to_ass_color(st.back_color, default_alpha=0x80)

    bold_val = -1 if st.bold else 0
    italic_val = -1 if st.italic else 0

    header = f"""[Script Info]
; Generated by lyrics_sync.py
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Lyrics,{st.font_name},{st.font_size},{pri_col},{sec_col},{out_col},{bak_col},{bold_val},{italic_val},0,0,100,100,{st.letter_spacing},0,1,{st.outline},{st.shadow},{st.alignment},{margin_l},{margin_r},{st.margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    dialogues = []
    tag_prefix = "\\" + st.karaoke_tag.lstrip("\\")
    for event in events:
        line = event["line"]
        words = line["words"]
        start, end = event["start"], event["end"]

        line_tags = []
        f_in = st.fade_in_ms
        f_out = st.fade_out_ms
        if st.opacity_trailing:
            f_in = max(180, f_in)
            f_out = max(350, f_out)
        if f_in > 0 or f_out > 0:
            line_tags.append(f"\\fad({int(f_in)},{int(f_out)})")
        if st.blur > 0:
            line_tags.append(f"\\blur{st.blur:g}")
        if st.pos_x is not None and st.pos_y is not None:
            line_tags.append(f"\\an{st.alignment}\\pos({int(round(st.pos_x))},{int(round(st.pos_y))})")
        if st.pop_scale > 0:
            target_scale = int(round(100 + st.pop_scale))
            line_tags.append(f"\\t(0,180,\\fscx{target_scale}\\fscy{target_scale})\\t(180,360,\\fscx100\\fscy100)")

        use_karaoke = bool(words and st.karaoke)
        if use_karaoke:
            tokens = [w["text"].lower() if st.lowercase else w["text"] for w in words]
        else:
            raw_text = line["text"].lower() if st.lowercase else line["text"]
            tokens = raw_text.split()
        plan = plan_line_fit(tokens, st.font_size, width, margin_l, margin_r, measure)
        if plan["font_size"]:
            line_tags.append(f"\\fs{plan['font_size']}")
        ev_l, ev_r = plan["margins"] or (0, 0)  # 0 = use the style's margins
        chunks = plan["chunks"]

        parts = [f"{{{ ''.join(line_tags) }}}"] if line_tags else []

        if use_karaoke:
            gap = words[0]["start"] - start
            if gap > 0.005:
                parts.append("{%s%d}" % (tag_prefix, round(gap * 100)))

            previous_end = words[0]["start"]
            for j, word in enumerate(words):
                if j > 0:
                    gap = word["start"] - previous_end
                    if gap > 0.005:
                        parts.append("{%s%d}" % (tag_prefix, round(gap * 100)))
                prefix = "" if j == 0 else " "
                pieces = chunks.get(j, [tokens[j]])
                total_chars = sum(len(c.rstrip("-")) if k < len(pieces) - 1 else len(c)
                                  for k, c in enumerate(pieces)) or 1
                word_cs = max(1, round((word["end"] - word["start"]) * 100))
                for k, piece in enumerate(pieces):
                    last = k == len(pieces) - 1
                    share = len(piece) if last else len(piece.rstrip("-"))
                    duration_cs = max(1, round(word_cs * share / total_chars))
                    tail = "" if last else "\\N"
                    parts.append("{%s%d}%s%s%s" % (
                        tag_prefix, duration_cs, prefix if k == 0 else "", ass_escape(piece), tail))
                previous_end = word["end"]

            remaining = end - previous_end
            if remaining > 0.005:
                parts.append("{%s%d}" % (tag_prefix, round(remaining * 100)))
        else:
            if chunks:
                text = " ".join("\\N".join(ass_escape(c) for c in chunks.get(i, [t]))
                                for i, t in enumerate(tokens))
            else:
                text = ass_escape(raw_text)
            parts.append(text)

        dialogues.append(
            f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Lyrics,,{ev_l},{ev_r},0,,{''.join(parts)}"
        )

    return header + "\n".join(dialogues) + "\n"


def estimate_offset(reference: Path, other: Path, seconds: float = 60.0, max_lag: float = 30.0,
                    sr: int = 8000) -> dict:
    """How much later (+) or earlier (-) ``other`` plays the same song than ``reference``.

    Cross-correlates the first ``seconds`` of both soundtracks. The result is what the "Subtitle
    Timing" offset of ``other`` should be so captions timed on ``reference`` line up: a caption at
    reference time T shows at T + offset. ``confidence`` is the normalised correlation peak
    (about 1 for the same audio, near 0 when nothing matches).
    """
    import numpy as np
    from scipy.signal import correlate, correlation_lags

    a = decode_mono(reference, sr, length=seconds)
    b = decode_mono(other, sr, length=seconds)
    n = min(len(a), len(b))
    if n < sr:
        raise RuntimeError("Not enough audio to compare (need at least a second).")
    a = a[:n] - a[:n].mean()
    b = b[:n] - b[:n].mean()
    norm = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if norm == 0.0:
        raise RuntimeError("One of the videos is silent, so the offset can't be measured.")
    corr = correlate(b, a, mode="full", method="fft")
    lags = correlation_lags(len(b), len(a), mode="full")
    keep = np.abs(lags) <= int(max_lag * sr)
    corr, lags = corr[keep], lags[keep]
    peak = int(np.argmax(corr))
    return {
        "offset": round(float(lags[peak]) / sr, 3),
        "confidence": round(float(max(0.0, min(1.0, corr[peak] / norm))), 3),
    }


def get_duration(video: Path) -> float:
    seconds = media_duration(video)
    if not seconds:
        raise RuntimeError(f"Could not determine duration of {video}")
    return seconds


def verify_ffmpeg_has_ass(ffmpeg_exe: str | None = None) -> bool:
    exe = ffmpeg_exe or find_ffmpeg()
    try:
        res = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True)
        return " ass " in res.stdout
    except Exception:
        return False


# Output formats. ``ref`` is the reference canvas (script pixels) that captions, ASS ``PlayRes`` and
# the studio's overlay maths use; libass scales it to the real file, so a 3840x2160 YouTube master
# is laid out as 1920x1080. ``safe_area`` is (top, bottom, left, right) in reference pixels: the
# bands the platform UI covers (mobile: Reels/TikTok status bar, caption + audio bar and action
# buttons; youtube: just a title-safe margin). The frame is shrunk uniformly to fit inside what is
# left, but only when the studio's "safe area" is switched on (``safe_default_on``).
FORMATS = {
    "mobile": {
        "label": "Mobile 9:16",
        "ref": (1080, 1920),
        "subdir": "",
        "safe_area": (130, 260, 50, 50),
        "safe_limits": {"top": 500, "bottom": 500, "sides": 250},
        "safe_default_on": True,
        "encode_profile": None,
        "extra_source_dirs": [],
        "caption_defaults": {},
    },
    "youtube": {
        "label": "YouTube 16:9",
        "ref": (1920, 1080),
        "subdir": "youtube",
        "safe_area": (54, 54, 96, 96),
        "safe_limits": {"top": 300, "bottom": 300, "sides": 500},
        "safe_default_on": False,
        "encode_profile": "youtube",
        # Compose videos are also looked up here (project-relative): the Stitch tab's default
        # output, so a fresh join shows up without copying it anywhere.
        "extra_source_dirs": ["oto_generated_clips/joined"],
        # lower-third captions on the 1920x1080 canvas: wide box, text sized for 1080 px of height
        "caption_defaults": {
            "font_size": 56, "margin_v": 110, "box_width": 1240, "alignment": 2,
            "pos_x": None, "pos_y": None, "outline": 3.0,
        },
    },
}
DEFAULT_FORMAT = "mobile"
SAFE_AREA_DEFAULT = FORMATS["mobile"]["safe_area"]
SAFE_AREA_REF = FORMATS["mobile"]["ref"]
SAFE_AREA_LIMITS = FORMATS["mobile"]["safe_limits"]


def get_format(name: str | None = None) -> dict:
    """Format definition by id (``None`` -> mobile); ``ValueError`` for an unknown id."""
    key = name or DEFAULT_FORMAT
    if key not in FORMATS:
        raise ValueError(f"unknown format {name!r} (use one of: {', '.join(FORMATS)})")
    return {"id": key, **FORMATS[key]}


def parse_safe_area(raw, fmt: str | None = None) -> tuple[int, int, int, int] | None:
    """Turn a request value into ``(top, bottom, left, right)`` or ``None`` (= full frame).

    ``false``/``null`` -> off, ``true`` -> the format's default, ``{"top", "bottom", "sides"}`` ->
    custom margins (clamped; left and right are always equal so the picture stays centred under
    the captions).
    """
    f = get_format(fmt)
    if raw is None or raw is False:
        return None
    if raw is True:
        return f["safe_area"]
    if not isinstance(raw, dict):
        raise ValueError("safe_area must be a boolean or an object with top/bottom/sides")
    top, bottom, side, _ = f["safe_area"]
    default = {"top": top, "bottom": bottom, "sides": side}
    vals = {}
    for key, limit in f["safe_limits"].items():
        try:
            v = float(raw.get(key, default[key]))
        except (TypeError, ValueError):
            raise ValueError(f"safe_area.{key} must be a number") from None
        vals[key] = int(min(max(round(v), 0), limit))
    return (vals["top"], vals["bottom"], vals["sides"], vals["sides"])


def _safe_area_geometry(safe_area, ref=SAFE_AREA_REF):
    """-> (top, left, box_w, box_h, scale) with box_* as fractions of the reference frame."""
    top, bottom, left, right = (max(0, int(v)) for v in safe_area)
    ref_w, ref_h = ref
    box_w = (ref_w - left - right) / ref_w
    box_h = (ref_h - top - bottom) / ref_h
    if box_w <= 0.2 or box_h <= 0.2:
        raise ValueError(f"safe area margins {safe_area} leave no room for the video")
    return top, left, box_w, box_h, min(box_w, box_h)


def _safe_area_origin(safe_area, ref=SAFE_AREA_REF) -> tuple[float, float, float]:
    """Top-left corner of the shrunk picture and its scale, in reference-frame pixels."""
    top, left, box_w, box_h, scale = _safe_area_geometry(safe_area, ref)
    ref_w, ref_h = ref
    x0 = left + (box_w * ref_w - scale * ref_w) / 2
    y0 = top + (box_h * ref_h - scale * ref_h) / 2
    return x0, y0, scale


def safe_area_style(style: "CaptionStyle", safe_area, ref=SAFE_AREA_REF) -> "CaptionStyle":
    """Move the captions so they stay on the same spot of the *picture* once the frame is shrunk
    into the safe area (font size and box width are kept so the text stays readable)."""
    if not safe_area:
        return style
    x0, y0, scale = _safe_area_origin(safe_area, ref)
    ref_h = ref[1]

    # alignment 1-3 anchor the text bottom at (height - margin_v), 7-9 the top at margin_v
    if style.alignment in (7, 8, 9):
        margin_v = round(y0 + style.margin_v * scale)
    else:
        margin_v = round(ref_h - (y0 + (ref_h - style.margin_v) * scale))
    return replace(
        style,
        margin_v=margin_v,
        pos_x=None if style.pos_x is None else round(x0 + style.pos_x * scale, 1),
        pos_y=None if style.pos_y is None else round(y0 + style.pos_y * scale, 1),
    )


def safe_area_frame(frame, safe_area, ref=SAFE_AREA_REF):
    """numpy twin of :func:`safe_area_filter`: shrink a BGR frame into the safe box over a blurred,
    darkened copy of itself (used by the studio's frame / clip preview)."""
    import cv2
    import numpy as np

    if not safe_area:
        return frame
    h, w = frame.shape[:2]
    x0, y0, scale = _safe_area_origin(safe_area, ref)
    fw = max(2, int(w * scale) // 2 * 2)
    fh = max(2, int(h * scale) // 2 * 2)
    small = cv2.resize(frame, (max(2, w // 8), max(2, h // 8)), interpolation=cv2.INTER_AREA)
    bg = cv2.GaussianBlur(small, (0, 0), 6)
    bg = cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    gray = bg.mean(axis=2, keepdims=True)
    bg = np.clip((gray + (bg - gray) * 0.85) - 0.22 * 255, 0, 255).astype(np.uint8)
    fg = cv2.resize(frame, (fw, fh), interpolation=cv2.INTER_AREA)
    x = int(x0 / ref[0] * w)
    y = int(y0 / ref[1] * h)
    ph, pw = min(fh, h - y), min(fw, w - x)
    bg[y : y + ph, x : x + pw] = fg[:ph, :pw]
    return bg


YOUTUBE_COLOR_ARGS = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
YOUTUBE_AUDIO_ARGS = ["-c:a", "aac", "-b:a", "320k", "-ar", "48000"]


def video_encode_args(profile: str | None) -> list[str] | None:
    """libx264 arguments for an output profile, or ``None`` for the caller's legacy settings.

    ``youtube``: high quality master for upload (no bitrate cap, BT.709 tagged).
    ``youtube_intermediate``: near-lossless scratch file that a later pass re-encodes.
    """
    if profile == "youtube":
        return ["-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p", *YOUTUBE_COLOR_ARGS]
    if profile == "youtube_intermediate":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", *YOUTUBE_COLOR_ARGS]
    return None


def safe_area_filter(safe_area: tuple[int, int, int, int], ref=SAFE_AREA_REF) -> str:
    """ffmpeg filtergraph that shrinks the whole frame into the safe box and fills the rest with a
    blurred, darkened copy of the frame. Margins are relative to the format's reference frame
    (``ref``), so any resolution of the same aspect works. Ends on the overlay output so ``,ass=...`` can follow."""
    top, left, box_w, box_h, scale = _safe_area_geometry(safe_area, ref)
    ref_w, ref_h = ref
    x = f"main_w*{left / ref_w:.6f}+(main_w*{box_w:.6f}-overlay_w)/2"
    y = f"main_h*{top / ref_h:.6f}+(main_h*{box_h:.6f}-overlay_h)/2"
    return (
        "split[bg][fg];"
        "[bg]boxblur=40:3,eq=brightness=-0.22:saturation=0.85[b];"
        f"[fg]scale=trunc(iw*{scale:.6f}/2)*2:trunc(ih*{scale:.6f}/2)*2[f];"
        f"[b][f]overlay=x='{x}':y='{y}'"
    )


def stage_ass(ass_file: Path) -> str:
    """ffmpeg ``ass=`` filter for a subtitle file. libass filter paths cannot contain unescaped
    spaces/colons, so the file is staged at a space-free temp path."""
    temp_ass = Path(tempfile.mkdtemp(prefix="lyrics_sync_ass_")) / "lyrics.ass"
    shutil.copyfile(ass_file, temp_ass)
    return f"ass={temp_ass}"


def render(
    video: Path,
    ass_file: Path,
    output: Path,
    ffmpeg: str,
    preview: tuple | None = None,
    on_progress=None,
    cancel_check=None,
    safe_area: tuple[int, int, int, int] | None = None,
    safe_area_ref=SAFE_AREA_REF,
    encode_profile: str | None = None,
    warp: dict | None = None,
):
    """Burn ``ass_file`` into ``video``. ``warp`` = ``{"ratio", "audio", "start", "fps"}`` plays the video sped
    up by ``ratio`` with a song version's sound (``audio``, ``start`` seconds into it for the first source
    frame) instead of the video's own; the ASS is then in output time (a preview starts at 0)."""
    from warp import audio_args
    from warp import video_filter as warp_video_filter

    ass_arg = stage_ass(ass_file)
    if safe_area:
        # Shrink the frame first, then burn the captions at full size on top of it.
        ass_arg = f"{safe_area_filter(safe_area, safe_area_ref)},{ass_arg}"
    cmd = [ffmpeg, "-hide_banner", "-y"]
    if preview:
        start, duration = preview
        cmd += ["-ss", str(start), "-t", str(duration)] + ([] if warp else ["-copyts"]) + ["-i", str(video)]
    else:
        cmd += ["-i", str(video)]
    video_args = video_encode_args(encode_profile) or [
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
    ]
    if warp and not warp.get("baked"):
        ratio = float(warp["ratio"])
        offset = float(preview[0]) if preview else 0.0
        out_len = (float(preview[1]) if preview else max(0.0, get_duration(video))) / ratio
        inputs, pre = audio_args(warp["audio"], (float(warp["start"]) + offset / ratio), out_len)
        cmd += inputs
        chain = f"{warp_video_filter(ratio)},fps={float(warp.get('fps') or 30):.3f},{ass_arg}"
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-vf", chain, *video_args, "-c:a", "aac", "-b:a", "256k",
                *(["-af", ",".join(pre)] if pre else []), "-t", f"{out_len:.3f}", "-movflags", "+faststart"]
    else:
        cmd += ["-vf", ass_arg, *video_args, "-c:a", "copy", "-movflags", "+faststart"]
    if on_progress:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd.append(str(output))

    print("Running:", " ".join(cmd))
    if not on_progress and not cancel_check:
        result = subprocess.run(cmd)
        if result.returncode != 0:
            sys.exit(f"ffmpeg failed with exit code {result.returncode}")
        print(f"Done: {output}")
        return

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    try:
        for line in proc.stdout:
            if cancel_check and cancel_check():
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise RuntimeError("Render cancelled by user")
            line = line.strip()
            if "=" in line and on_progress:
                k, v = line.split("=", 1)
                on_progress(k, v)
        proc.wait()
        if proc.returncode != 0:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"ffmpeg failed with exit code {proc.returncode}: {err[-400:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
    print(f"Done: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", type=Path, nargs="?", help="input video (omit with --song)")
    parser.add_argument("lyrics", type=Path, nargs="?", help="lyric .txt file (omit with --song)")
    parser.add_argument("audio", type=Path, nargs="?", help="audio to align against (default: video audio)")
    parser.add_argument("--song", help="use the assets of this song in the library (songs/<name>/)")
    parser.add_argument("--audio", type=Path, dest="audio_opt", help="align against this audio instead of the video audio")
    parser.add_argument("-o", "--output", type=Path, help="output video (default: <video> - lyrics.mp4)")
    parser.add_argument("--model", default="small", help="Whisper model size (default: small)")
    parser.add_argument("--language", default="es", help="lyric language (default: es)")
    parser.add_argument("--font", default="Helvetica", help="caption font (default: Helvetica)")
    parser.add_argument("--fontsize", type=int, default=48, help="caption font size (default: 48)")
    parser.add_argument("--no-safe-area", action="store_true",
                        help="keep the full frame (default shrinks it into the Reels/TikTok safe area)")
    parser.add_argument("--margin-v", type=int, default=760, help="bottom margin in pixels (default: 760)")
    parser.add_argument("--box-width", type=int, help="subtitle column box width in pixels (e.g. 700)")
    parser.add_argument("--no-lowercase", action="store_true", help="keep original lyric casing (default: lowercase)")
    parser.add_argument("--project-root", type=Path, help="override project root directory")
    parser.add_argument("--ass-only", action="store_true", help="write the .ass file but do not render")
    parser.add_argument("--timings", type=Path, help="write aligned line timings as JSON (default in --song mode: <output>.json)")
    parser.add_argument("--preview", nargs=2, type=float, metavar=("START", "DURATION"), help="render only a preview segment")
    args = parser.parse_args()

    global PROJECT_ROOT
    if args.project_root:
        PROJECT_ROOT = args.project_root.expanduser().resolve()

    if args.song:
        import library

        entry = library.Library(PROJECT_ROOT).get(args.song)
        if entry is None:
            sys.exit(f"No song {args.song!r} in {PROJECT_ROOT / library.SONGS_DIRNAME} (create it in the Songs tab).")
        video = args.video or entry.video_source(entry.default_video("mobile"))
        if video is None:
            sys.exit(f"{entry.name!r} has no mobile video (set one in the Songs tab).")
        video = video.expanduser().resolve()
        lyrics = args.lyrics or entry.lyrics
        if lyrics is None:
            sys.exit(f"{entry.name!r} has no lyrics yet (add them in the Songs tab).")

        audio_arg = args.audio_opt or args.audio
        if audio_arg is None and not has_audio(video):
            audio_arg = entry.master
            if audio_arg is None:
                sys.exit(f"{video.name} has no audio and {entry.name!r} has no master.")
        if audio_arg is None and entry.master:
            print(f"Note: aligning against video audio; master available at {entry.master.name} (pass --audio to use it).")

        output = args.output or entry.exports_dir("mobile") / f"{entry.name} - lyrics.mp4"
        timings = args.timings or entry.timings_path
    else:
        if not args.video or not args.lyrics:
            parser.error("provide video and lyrics, or use --song")
        video = args.video
        lyrics = args.lyrics
        audio_arg = args.audio_opt or args.audio
        output = args.output or video.with_name(f"{video.stem} - lyrics.mp4")
        timings = args.timings

    video = video.expanduser().resolve()
    lyrics = lyrics.expanduser().resolve()
    audio = audio_arg.expanduser().resolve() if audio_arg else video
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if timings:
        timings = timings.expanduser().resolve()
        timings.parent.mkdir(parents=True, exist_ok=True)

    print(f"Video:  {video}")
    print(f"Lyrics: {lyrics}")
    if audio_arg:
        print(f"Audio:  {audio}")

    lines = parse_lyrics(lyrics)
    print(f"Parsed {len(lines)} lyric lines from {lyrics.name}")

    if audio_arg is None:
        # Extract audio to a temporary 16 kHz mono WAV for stable-ts.
        ffmpeg = find_ffmpeg()
        temp_dir = Path(tempfile.mkdtemp(prefix="lyrics_sync_audio_"))
        audio = temp_dir / "audio.wav"
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(audio)],
            check=True,
        )

    aligned = align_lyrics(audio, lines, args.model, args.language)

    if timings:
        timings.write_text(json.dumps(aligned, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Wrote timings: {timings}")

    duration = get_duration(video)
    cli_style = CaptionStyle(
        font_name=args.font,
        font_size=args.fontsize,
        margin_v=args.margin_v,
        box_width=args.box_width,
        lowercase=not args.no_lowercase,
    )
    safe_area = None if args.no_safe_area else SAFE_AREA_DEFAULT
    ass_text = build_ass(
        aligned,
        duration,
        style=safe_area_style(cli_style, safe_area),
    )
    ass_file = output.with_suffix(".ass")
    ass_file.write_text(ass_text, encoding="utf-8")
    print(f"Wrote subtitles: {ass_file}")

    if not args.ass_only:
        render(
            video, ass_file, output, find_ffmpeg(),
            preview=tuple(args.preview) if args.preview else None,
            safe_area=safe_area,
        )


if __name__ == "__main__":
    main()
