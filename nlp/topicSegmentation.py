"""
Detect topic changes between completed lecture sentences using a
pretrained cross-segment DistilBERT model.
"""
from bisect import bisect_right
from dataclasses import replace
from math import isfinite
from pathlib import Path
import tomllib
import torch
from transformers import AutoTokenizer, AutoModelForSequenceClassification
from shared.contracts import AudioWindow, TranscriptSegment, TopicBoundary

configPath = Path(__file__).with_name("config.toml")
with configPath.open("rb") as file:
    config = tomllib.load(file)["topicSegmentation"]

class TopicSegmenter:
    def __init__(self):
        self.contextSentenceCount = config["contextSentenceCount"]
        self.boundaryThreshold = config["boundaryThreshold"]
        self.minTopicDurationSec = config["minTopicDurationSec"]
        self.batchSize = config["batchSize"]
        self.rightContextFirst = config["rightContextFirst"]
        if type(self.contextSentenceCount) is not int or self.contextSentenceCount < 1:
            raise ValueError("contextSentenceCount must be a positive integer.")
        if not 0 <= self.boundaryThreshold <= 1:
            raise ValueError("boundaryThreshold must be between 0 and 1.")
        if not isfinite(self.minTopicDurationSec) or self.minTopicDurationSec < 0:
            raise ValueError("minTopicDurationSec must be finite and non-negative.")
        if type(self.batchSize) is not int or self.batchSize < 1:
            raise ValueError("batchSize must be a positive integer.")
        if type(self.rightContextFirst) is not bool:
            raise ValueError("rightContextFirst must be a boolean.")

        device = config["device"]
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = torch.device(device)
        self.tokenizer = AutoTokenizer.from_pretrained(config["modelName"])
        self.model = AutoModelForSequenceClassification.from_pretrained(
            config["modelName"]
        ).to(self.device)
        self.model.eval()
        if self.model.config.num_labels != 2:
            raise ValueError("Topic segmentation requires a binary classifier.")

        # BlueOrangeDigital documents label 1 as DIFFERENT.
        self.boundaryLabel = 1
        maxLength = min(
            512,
            self.tokenizer.model_max_length,
            self.model.config.max_position_embeddings
        )
        self.contextTokenLimit = (
            maxLength - self.tokenizer.num_special_tokens_to_add(pair=True)
        ) // 2
        if self.contextTokenLimit < 1:
            raise ValueError("The model has insufficient input capacity.")

        self.lectureID = None
        self.sentences: list[TranscriptSegment] = []
        self.candidateScores: dict[int, float] = {}
        self.boundaryTimes: list[float] = []
        self.nextCandidate = 1
        self.nextDecision = 1
        self.finished = False

    def accumulateSentence(self, sentence: TranscriptSegment):
        """Accept one finalized sentence reconstructed by LinguisticAnalyzer."""
        if self.finished:
            raise ValueError("This lecture has already been finalized.")
        self._checkLectureID(sentence.lectureID)
        if sentence.index != len(self.sentences):
            raise ValueError("Sentence indices must be contiguous, starting at zero.")
        if not sentence.text.strip():
            raise ValueError("A sentence must contain text.")
        if not (
            isfinite(sentence.startSec)
            and isfinite(sentence.endSec)
            and 0 <= sentence.startSec <= sentence.endSec
        ):
            raise ValueError("Invalid sentence timestamps.")
        if self.sentences and sentence.startSec < self.sentences[-1].startSec:
            # Whisper sometimes gives a sentence that starts slightly before the previous one.
            # Keep the order by moving its start to the previous sentence's start (on a copy).
            start = self.sentences[-1].startSec
            sentence = replace(sentence, startSec=start, endSec=max(sentence.endSec, start))
        self.lectureID = sentence.lectureID
        self.sentences.append(sentence)

    def extractBoundaries(
        self, windows: list[AudioWindow], final: bool = False
    ) -> list[TopicBoundary]:
        """
        Return all confirmed boundaries so far, not just the new ones.
        For live processing, supply the windows received so far and leave
        final=False. After transcription and sentence reconstruction have
        been flushed, call with final=True to process the remaining candidates.
        Repeated calls do not classify the same candidate again.
        """
        for window in windows:
            self._checkLectureID(window.lectureID)
            self.lectureID = window.lectureID
        if not self.finished:
            self._scoreCandidates(final)
            self._confirmBoundaries(final)
            self.finished = final
        # Audio windows may have different durations. Resolve the actual
        # containing interval rather than dividing by a fixed window length.
        starts = [window.startSec for window in windows]
        boundaries = []
        for timeSec in self.boundaryTimes:
            position = bisect_right(starts, timeSec) - 1
            if position < 0 or not timeSec < windows[position].endSec:
                raise ValueError(f"No audio window contains boundary at {timeSec}s.")
            window = windows[position]
            boundaries.append(TopicBoundary(
                lectureID=window.lectureID,
                windowIndex=window.index,
                timeSec=timeSec,
            ))
        return boundaries

    def _scoreCandidates(self, final: bool):
        """Classify each ready gap between sentences once, in batches."""
        sentenceCount = len(self.sentences)
        # Candidate i denotes the gap immediately before sentence i.
        # During live processing, wait for all requested right-side context.
        stop = (
            sentenceCount if final
            else sentenceCount - self.contextSentenceCount + 1
        )
        while self.nextCandidate < stop:
            indices = list(range(
                self.nextCandidate,
                min(stop, self.nextCandidate + self.batchSize)
            ))
            inputs = [self._encodeCandidate(index) for index in indices]
            batch = self.tokenizer.pad(
                inputs, padding=True, return_tensors="pt"
            )
            batch = {name: value.to(self.device) for name, value in batch.items()}

            with torch.inference_mode():
                logits = self.model(**batch).logits
                scores = torch.softmax(logits, dim=-1)[:, self.boundaryLabel]
            for index, score in zip(indices, scores.cpu().tolist()):
                self.candidateScores[index] = float(score)
            self.nextCandidate += len(indices)

    def _encodeCandidate(self, index: int) -> dict:
        """Encode both sides, preserving tokens nearest the candidate gap."""
        count = self.contextSentenceCount
        left = " ".join(
            sentence.text for sentence in self.sentences[max(0, index - count):index]
        )
        right = " ".join(
            sentence.text for sentence in self.sentences[index:index + count]
        )
        leftIDs = self.tokenizer.encode(left, add_special_tokens=False)
        rightIDs = self.tokenizer.encode(right, add_special_tokens=False)
        leftIDs = leftIDs[-self.contextTokenLimit:]
        rightIDs = rightIDs[:self.contextTokenLimit]
        first, second = (
            (rightIDs, leftIDs) if self.rightContextFirst
            else (leftIDs, rightIDs)
        )
        # DistilBERT expects [CLS] first [SEP] second [SEP].
        clsID = self.tokenizer.cls_token_id
        sepID = self.tokenizer.sep_token_id
        inputIDs = [clsID, *first, sepID, *second, sepID]
        return {"input_ids": inputIDs, "attention_mask": [1] * len(inputIDs)}

    def _confirmBoundaries(self, final: bool):
        """Keep thresholded local score peaks separated by a minimum duration."""
        while self.nextDecision < self.nextCandidate:
            index = self.nextDecision
            if not final and index + 1 >= self.nextCandidate:
                break  # Wait for the next score to confirm a local peak.
            score = self.candidateScores[index]
            previous = self.candidateScores.get(index - 1, -1.0)
            following = self.candidateScores.get(index + 1, -1.0)
            timeSec = self.sentences[index].startSec
            lastBoundary = self.boundaryTimes[-1] if self.boundaryTimes else 0.0
            if (
                score >= self.boundaryThreshold
                and score > previous
                and score >= following
                and timeSec > lastBoundary
                and timeSec - lastBoundary >= self.minTopicDurationSec
            ):
                self.boundaryTimes.append(timeSec)
            self.nextDecision += 1

    def _checkLectureID(self, lectureID: str):
        """Prevent state from mixing across lectures."""
        if not isinstance(lectureID, str) or not lectureID.strip():
            raise ValueError("A non-empty lectureID is required.")
        if self.lectureID is not None and lectureID != self.lectureID:
            raise ValueError("Create a new TopicSegmenter for each lecture.")