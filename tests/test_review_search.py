import importlib.util
from pathlib import Path
import sys
import unicodedata
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import appa_review_search as review


def cue(text, start=0, end=10, track="a", rms=-30, details=()):
    return {"trackId": track, "start": start, "end": end, "text": text, "rmsDbfs": rms, "details": details}


def detail(text, start, end, rms, char_start=None):
    timing = {"start": start, "end": end, "text": text, "rmsDbfs": rms}
    if char_start is not None:
        timing.update(textStart=char_start, textEnd=char_start + len(text))
    return timing


class ReviewSearchTests(unittest.TestCase):
    def test_short_interjection_only_matches_a_standalone_utterance(self):
        rows = [
            cue("야구 이야기야. 뭐야?", 0, 1),
            cue("아니야, 그냥 말해.", 1, 2),
            cue("😎 -야!빨리 와.", 2, 3),
            cue("야, 어디 가?", 3, 4),
            cue("야야, 이건 뭐야!", 4, 5),
        ]
        index = review.SearchIndex(rows)
        self.assertEqual([item["cueIndex"] for item in index.search("야")], [2, 3])
        self.assertEqual(index.search("야")[0]["matchSpans"], [[4, 5]])
        self.assertEqual([item["cueIndex"] for item in index.search("야!")], [2])

    def test_phrase_and_cue_rms_speaker_filter_and_original_indexes(self):
        rows = [
            cue("그 대문자와 소문자는 어렵지.", 5, 6, "b", -29),
            cue("대문자 소문자 맞습니다.", 1, 2, rms=-35),
            cue("대문자부터 입력해요.", 2, 3, rms=-27),
            cue("기왕이면 소문자가 편해요.", 3, 4, rms=-25),
            cue("대문자와 소문자 다 쓰죠.", 4, 5, rms=None),
        ]
        index = review.SearchIndex(rows, track_names={"a": "한사람", "b": "다른사람"})
        self.assertEqual([item["cueIndex"] for item in index.search("대문자 소문자")], [1, 4, 0])
        self.assertEqual([item["cueIndex"] for item in index.search("대문자 소문자", track_id="b", min_rms=-30)], [0])
        self.assertEqual([item["cueIndex"] for item in index.search("다른사람")], [0])
        self.assertEqual([item["cueIndex"] for item in index.search("대문자 소문자", offset=1, limit=1)], [4])
        self.assertEqual(index.search("대문자 소문자")[0]["matchSpans"], [[0, 7]])
        self.assertEqual(index.search("대문자 소문자", min_rms=-28), [])

    def test_detail_returns_only_the_aligned_words_and_filters_their_own_rms(self):
        text = "다시 준비를 했을 때 웃었죠."
        words = [detail("준비를", 1.2, 1.4, -38, 3), detail("했을", 1.5, 1.8, -28, 7),
                 detail("때", 1.9, 2, -33, 10), detail("웃었죠.", 2.1, 2.8, -25, 12)]
        index = review.SearchIndex([cue(text)], [{"rmsDbfs": -31, "details": words}])
        results = index.search('"준비를 했을 때"', mode="detail")
        self.assertEqual([(x["text"], x["start"], x["end"], x["rmsDbfs"]) for x in results],
                         [("준비를", 1.2, 1.4, -38), ("했을", 1.5, 1.8, -28), ("때", 1.9, 2, -33)])
        self.assertEqual([x["text"] for x in index.search("준비를 했을 때", mode="detail", min_rms=-30)], ["했을"])
        self.assertEqual([x["text"] for x in index.search("준비를 웃었죠", mode="detail")], ["준비를", "웃었죠."])
        self.assertEqual(index.search("준비를 있어", mode="detail"), [])
        self.assertEqual(index.search("준비를", mode="detail")[0]["matchSpans"], [[0, 3]])
        self.assertEqual(index.search("준비를", min_rms=-30), [])

    def test_detail_without_character_offsets_keeps_repeated_surface_words_distinct(self):
        rows = [cue("야! 야구 야?", details=[detail("야!", 1, 2, -40), detail("야구", 2, 3, -25),
                                             detail("야?", 3, 4, -30)])]
        result = review.SearchIndex(rows).search("야", mode="detail")
        self.assertEqual([(r["text"], r["start"], r["matchSpans"]) for r in result],
                         [("야!", 1, [[0, 1]]), ("야?", 3, [[0, 1]])])

    def test_detail_search_preserves_single_cue_timing_provenance(self):
        fallback = {**detail("야!", 1, 1.8, -29), "timing": "single-cue"}
        native = detail("야!", 3.2, 3.6, -31)
        index = review.SearchIndex([
            cue("야!", 1, 1.8, details=[fallback]),
            cue("야! 가자.", 3, 4, details=[native]),
        ])
        first, second = index.search("야", mode="detail")
        self.assertEqual(first["timing"], "single-cue")
        self.assertNotIn("timing", second)
        self.assertTrue(all("timing" not in match for match in index.search("야")))

    def test_nfc_literal_can_mark_decomposed_original_text(self):
        decomposed = unicodedata.normalize("NFD", "야")
        index = review.SearchIndex([cue("😀 " + decomposed + "!")])
        result = index.search("야")[0]
        self.assertEqual(result["text"], "😀 " + decomposed + "!")
        self.assertEqual(result["matchSpans"], [[3, 3 + len(decomposed)]])

    def test_without_analyzer_exact_words_and_rms_still_work(self):
        with patch.object(review, "_engine", return_value=None):
            review._terms.cache_clear()
            try:
                index = review.SearchIndex([cue("사진도 또 있었어요."), cue("사진이 한 장이네요.", 2)])
                self.assertEqual([item["cueIndex"] for item in index.search('"사진도 또"')], [0])
                self.assertEqual(index.search("사진도 또", min_rms=-20), [])
            finally:
                review._terms.cache_clear()

    @unittest.skipUnless(importlib.util.find_spec("kiwipiepy"), "Install Korean morphology dependency")
    def test_verb_and_derivational_stems_match_colloquial_endings(self):
        rows = [
            cue("야, 말했어요."),
            cue("말하셨어요", 2),
            cue("집에서 먹고 갔습니다.", 3),
            cue("문자를 썼어요.", 4),
            cue("소문자도 썼어요.", 5),
        ]
        index = review.SearchIndex(rows)
        words = index.search("말하다")
        self.assertEqual([x["cueIndex"] for x in words], [0, 1])
        self.assertEqual([x["matchSpans"] for x in words], [[[3, 7]], [[0, 5]]])
        self.assertEqual([x["cueIndex"] for x in index.search("먹다 가다")], [2])
        self.assertEqual([x["cueIndex"] for x in index.search("야 말하다")], [0])
        self.assertEqual([x["cueIndex"] for x in index.search("소문자")], [4])

    @unittest.skipUnless(importlib.util.find_spec("kiwipiepy"), "Install Korean morphology dependency")
    def test_phrase_morphology_cannot_cross_sentence_punctuation(self):
        rows = [cue("먹고 말했어요.", 0), cue("먹어요. 말했어요.", 20)]
        index = review.SearchIndex(rows)
        self.assertEqual([x["cueIndex"] for x in index.search('"먹다 말하다"')], [0])
        self.assertEqual([x["cueIndex"] for x in index.search("먹다 말하다")], [0, 1])


if __name__ == "__main__":
    unittest.main()
