# backend/core/sentence_buffer.py
"""句子切分缓冲：累积流式文本，遇到句末标点切出一个完整句子"""

_SENTENCE_ENDINGS = "。！？!?."


class SentenceBuffer:
    """累积流式文本，遇到句末标点切出一个完整句子"""

    def __init__(self, min_len: int = 2):
        self.buffer = ""
        self.min_len = min_len

    def feed(self, text: str) -> list[str]:
        self.buffer += text
        sentences = []
        start = 0
        for i, ch in enumerate(self.buffer):
            if ch in _SENTENCE_ENDINGS:
                sentence = self.buffer[start:i + 1].strip()
                if len(sentence) >= self.min_len:
                    sentences.append(sentence)
                start = i + 1
        self.buffer = self.buffer[start:]
        return sentences

    def flush(self) -> str:
        result = self.buffer.strip()
        self.buffer = ""
        return result