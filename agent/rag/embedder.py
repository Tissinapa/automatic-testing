import torch
from typing import Protocol


class Embedder(Protocol):
    name: str
    
    def embed(self, texts: list[str]) -> list[list[float]]: ...

class SentenceTransformerEmbedder:
    def __init__(self, model: str = "Alibaba-NLP/gte-modernbert-base", max_tokens: int = 512):
        from sentence_transformers import SentenceTransformer
        self.name = model
        self._m = SentenceTransformer(model, model_kwargs={"dtype": torch.float32})
        self._m.max_seq_length = max_tokens # 8192 maximum
        
    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._m.encode(texts, batch_size=16 , normalize_embeddings=True, show_progress_bar=True).tolist()