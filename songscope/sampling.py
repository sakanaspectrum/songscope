import math


def clip_ranges(frames: int, sample_rate: int) -> list[tuple[int, int]]:
    count = min(4, max(1, math.ceil(frames / sample_rate / 24)))
    if frames <= 96 * sample_rate:
        edges = [index * frames // count for index in range(count + 1)]
        return list(zip(edges[:-1], edges[1:]))
    last_start = frames - 24 * sample_rate
    return [(index * last_start // 3, index * last_start // 3 + 24 * sample_rate) for index in range(4)]


def sampling_plan(frames: int, sample_rate: int) -> list[dict]:
    return [{"start": round(start / sample_rate, 3), "end": round(end / sample_rate, 3)}
            for start, end in clip_ranges(frames, sample_rate)]
