"""Turn a job into tasks.

single:     [transcode]
segmented:  [video_segment × N] + [audio]? → [assemble]   (assemble waits on the rest)

Segment boundaries are whole frames: segment k covers frames
[k·F, min((k+1)·F, total)) where F = round(segment_seconds · fps).
"""

from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class SegmentPlan:
    seq: int
    start_frame: int
    frame_count: int


def plan_segments(total_frames: int, rate: Fraction, segment_seconds: int) -> list[SegmentPlan]:
    if total_frames <= 0:
        raise ValueError("total_frames must be positive")
    per = max(1, round(segment_seconds * rate))
    return [
        SegmentPlan(seq=i, start_frame=start, frame_count=min(per, total_frames - start))
        for i, start in enumerate(range(0, total_frames, per))
    ]


# Relative cost of the non-segment tasks, used to weight job progress.
AUDIO_WEIGHT_SHARE = 0.03
ASSEMBLE_WEIGHT_SHARE = 0.02
