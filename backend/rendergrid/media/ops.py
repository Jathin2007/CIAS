"""FFmpeg command builders and output parsers for Phase 8 media operations.

Every command is an argument list built from validated parameters; no user text ever enters a
filter expression (watermark text goes through a file with expansion disabled; paths are
server-generated and checked against a strict pattern)."""

import re
from pathlib import Path

from rendergrid.media.ffmpeg import PROGRESS_ARGS, _base

_SAFE_PATH = re.compile(r"^/[A-Za-z0-9/_.-]+$")
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _safe(p: Path) -> str:
    s = str(p)
    if not _SAFE_PATH.match(s):
        raise ValueError("path contains characters not allowed in a filter expression")
    return s


def _scale(max_height: int | None) -> list[str]:
    return [f"scale=-2:'trunc(min(ih,{int(max_height)})/2)*2'"] if max_height else []


# ---- format conversion ----------------------------------------------------------------------

CONTAINER = {"webm": ".webm", "mkv": ".mkv", "mov": ".mov", "mp4_hevc": ".mp4", "gif": ".gif"}
CONTENT_TYPE = {"webm": "video/webm", "mkv": "video/x-matroska", "mov": "video/quicktime", "mp4_hevc": "video/mp4",
                "gif": "image/gif"}
_CRF = {"webm": {"high": 30, "balanced": 34, "small": 38}, "mkv": {"high": 20, "balanced": 23, "small": 28},
        "mov": {"high": 20, "balanced": 23, "small": 28}, "mp4_hevc": {"high": 24, "balanced": 28, "small": 32}}
GIF_MAX_SECONDS = 15


def build_convert_cmd(src: Path, dest: Path, fmt: str, max_height: int | None, quality: str, threads: int) -> list[str]:
    if fmt == "gif":
        h = min(int(max_height or 480), 480)
        graph = (f"[0:v]fps=10,scale=-2:'trunc(min(ih,{h})/2)*2':flags=lanczos,split[a][b];"
                 "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4")
        return [*_base(threads), "-t", str(GIF_MAX_SECONDS), "-i", str(src), "-filter_complex", graph,
                "-loop", "0", *PROGRESS_ARGS, str(dest)]
    crf = str(_CRF[fmt][quality])
    vf = _scale(max_height)
    v = {"webm": ["-c:v", "libvpx-vp9", "-crf", crf, "-b:v", "0", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4"],
         "mkv": ["-c:v", "libx264", "-preset", "veryfast", "-crf", crf],
         "mov": ["-c:v", "libx264", "-preset", "veryfast", "-crf", crf],
         "mp4_hevc": ["-c:v", "libx265", "-preset", "fast", "-crf", crf, "-tag:v", "hvc1", "-x265-params", "log-level=error"]}[fmt]
    a = ["-c:a", "libopus", "-b:a", "96k"] if fmt == "webm" else ["-c:a", "aac", "-b:a", "128k"]
    extra = ["-movflags", "+faststart"] if fmt in ("mov", "mp4_hevc") else []
    return [*_base(threads), "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", *v, "-pix_fmt", "yuv420p",
            *(["-vf", ",".join(vf)] if vf else []), "-threads", str(threads), *a, *extra, *PROGRESS_ARGS, str(dest)]


# ---- watermark ------------------------------------------------------------------------------

POSITIONS = {"top_left": ("24", "24"), "top_right": ("w-tw-24", "24"), "bottom_left": ("24", "h-th-24"),
             "bottom_right": ("w-tw-24", "h-th-24"), "center": ("(w-tw)/2", "(h-th)/2")}


def build_watermark_cmd(src: Path, dest: Path, textfile: Path, position: str, font_size: int, opacity: float,
                        threads: int) -> list[str]:
    x, y = POSITIONS[position]
    op = f"{float(opacity):.2f}"
    box = f"{float(opacity) * 0.45:.2f}"
    dt = (f"drawtext=fontfile={FONT}:textfile={_safe(textfile)}:expansion=none:fontsize={int(font_size)}:"
          f"fontcolor=white@{op}:box=1:boxcolor=black@{box}:boxborderw=10:x={x}:y={y}")
    return [*_base(threads), "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-vf", dt,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-threads", str(threads),
            "-c:a", "copy", "-movflags", "+faststart", *PROGRESS_ARGS, str(dest)]


# ---- HLS ------------------------------------------------------------------------------------

def hls_heights(requested: list[int], src_height: int | None) -> list[int]:
    """Never upscale; if every requested rendition is larger than the source, keep the source size."""
    hs = sorted({h for h in requested if not src_height or h <= src_height})
    return hs or [int(src_height or 360) // 2 * 2]


def build_hls_cmd(src: Path, outdir: Path, heights: list[int], segment_seconds: int, has_audio: bool,
                  threads: int) -> list[str]:
    n = len(heights)
    split = f"[0:v]split={n}" + "".join(f"[s{i}]" for i in range(n)) + ";" if n > 1 else "[0:v]null[s0];"
    graph = split + ";".join(f"[s{i}]scale=-2:{h}[v{i}]" for i, h in enumerate(heights))
    maps: list[str] = []
    for i, h in enumerate(heights):
        maps += ["-map", f"[v{i}]"]
        if has_audio:
            maps += ["-map", "0:a:0"]
    rates = []
    for i, h in enumerate(heights):
        kbps = {240: 400, 360: 800, 480: 1400, 720: 2800, 1080: 5000}.get(h, 1500)
        rates += [f"-b:v:{i}", f"{kbps}k", f"-maxrate:v:{i}", f"{int(kbps * 1.2)}k", f"-bufsize:v:{i}", f"{kbps * 2}k"]
    stream_map = " ".join(f"v:{i},a:{i}" if has_audio else f"v:{i}" for i in range(n))
    seg = int(segment_seconds)
    return [*_base(threads), "-i", str(src), "-filter_complex", graph, *maps,
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", *rates,
            "-force_key_frames", f"expr:gte(t,n_forced*{seg})", "-sc_threshold", "0",
            *(["-c:a", "aac", "-b:a", "96k", "-ac", "2"] if has_audio else []),
            "-f", "hls", "-hls_time", str(seg), "-hls_playlist_type", "vod", "-hls_flags", "independent_segments",
            "-hls_segment_filename", str(outdir / "v%v" / "seg_%03d.ts"), "-master_pl_name", "master.m3u8",
            "-var_stream_map", stream_map, *PROGRESS_ARGS, str(outdir / "v%v" / "index.m3u8")]


# ---- measurements ---------------------------------------------------------------------------

def build_quality_cmd(distorted: Path, reference: Path, ref_w: int, ref_h: int, threads: int) -> list[str]:
    """SSIM and PSNR of an encode against its source (scaled back to the source size)."""
    graph = (f"[0:v]scale={int(ref_w)}:{int(ref_h)}:flags=bicubic,setsar=1,split[d1][d2];"
             "[1:v]setsar=1,split[r1][r2];[d1][r1]ssim;[d2][r2]psnr")
    return ["ffmpeg", "-hide_banner", "-nostdin", "-threads", str(threads), "-i", str(distorted), "-i", str(reference),
            "-filter_complex", graph, "-f", "null", "-"]


def parse_quality(stderr: str) -> dict:
    out: dict = {}
    m = re.search(r"SSIM Y:([\d.]+).*?All:([\d.]+) \(([\d.inf]+)\)", stderr)
    if m:
        out.update(ssim_y=float(m.group(1)), ssim=float(m.group(2)),
                   ssim_db=None if m.group(3) == "inf" else float(m.group(3)))
    m = re.search(r"PSNR y:([\d.inf]+).*?average:([\d.inf]+)", stderr)
    if m:
        out.update(psnr_y=None if m.group(1) == "inf" else float(m.group(1)),
                   psnr=None if m.group(2) == "inf" else float(m.group(2)))
    return out


def build_loudness_cmd(src: Path, threads: int) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-nostdin", "-threads", str(threads), "-i", str(src), "-map", "0:a:0",
            "-af", "ebur128=framelog=quiet:peak=true", "-f", "null", "-"]


def parse_loudness(stderr: str) -> dict:
    out = {}
    for key, pat in (("integrated_lufs", r"I:\s+(-?[\d.]+) LUFS"), ("loudness_range_lu", r"LRA:\s+(-?[\d.]+) LU"),
                     ("true_peak_dbfs", r"Peak:\s+(-?[\d.]+) dBFS")):
        found = re.findall(pat, stderr)
        if found:
            out[key] = float(found[-1])
    return out


def build_scenes_cmd(src: Path, metafile: Path, threshold: float, threads: int) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-nostdin", "-threads", str(threads), "-i", str(src), "-map", "0:v:0",
            "-vf", f"scdet=threshold={float(threshold):.1f}:sc_pass=1,metadata=print:file={_safe(metafile)}",
            "-f", "null", "-"]


def parse_scenes(text: str) -> list[dict]:
    scenes, t = [], None
    for line in text.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        m = re.search(r"lavfi\.scd\.score=([\d.]+)", line)
        if m and t is not None:
            scenes.append({"time_s": round(t, 3), "score": round(float(m.group(1)), 2)})
            t = None
    return scenes


def build_energy_cmd(src: Path, metafile: Path, threads: int) -> list[str]:
    """Per-second RMS level of the audio (dB), for highlight scoring."""
    return ["ffmpeg", "-hide_banner", "-nostdin", "-threads", str(threads), "-i", str(src), "-map", "0:a:0",
            "-af", f"aresample=16000,asetnsamples=n=16000:p=0,astats=metadata=1:reset=1,"
                   f"ametadata=print:key=lavfi.astats.Overall.RMS_level:file={_safe(metafile)}",
            "-f", "null", "-"]


def parse_energy(text: str) -> list[float]:
    vals = []
    for m in re.finditer(r"lavfi\.astats\.Overall\.RMS_level=(-?[\d.]+|-inf)", text):
        v = m.group(1)
        vals.append(-120.0 if v == "-inf" else float(v))
    return vals
