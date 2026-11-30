"""Project saved recognizer timestamps onto the review's track-local audible regions."""

from bisect import bisect_right


class TimeRanges:
    def __init__(self, intervals):
        self.intervals = intervals
        self.ends = [end for _, end in intervals]

    def intersections(self, start, end):
        index = bisect_right(self.ends, start)
        while index < len(self.intervals):
            left, right = self.intervals[index]
            if left >= end:
                break
            yield max(left, start), min(right, end)
            index += 1


def audible_transcript(packet, gate_by_track, speech_by_track, cutoff):
    """Retain each text once, only when it can be placed in one audible gate."""
    gates = {key: TimeRanges([(g["start"], g["end"]) for g in ranges])
             for key, ranges in gate_by_track.items()}
    speech = {key: TimeRanges(ranges) for key, ranges in speech_by_track.items()}
    segments = []
    for cue in packet.get("segments", []):
        track_id = cue["trackId"]
        gate = gates.get(track_id)
        start, end = max(0, cue["start"]), min(cue["end"], cutoff)
        if gate is None or start >= end:
            continue
        matches = []
        voice = speech.get(track_id)
        for left, right in gate.intersections(start, end):
            if voice is not None:
                pieces = list(voice.intersections(left, right))
                if not pieces:
                    continue
                left, right = pieces[0][0], pieces[-1][1]
            matches.append((left, right))
        # Legacy cues have phrase timestamps, so words spanning different gates
        # cannot be assigned to either gate without another recognition pass.
        if len(matches) == 1:
            left, right = matches[0]
            segments.append({**cue, "start": left, "end": right})
    return {**packet, "segments": segments}
