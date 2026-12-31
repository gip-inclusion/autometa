"""Teaches a public name model to tell users from professionals, on invented tickets only, then puts it in place."""

# uv run --with torch==2.16.0 --with transformers==5.27.1 --with sentencepiece==0.2.3 --with onnx==1.24.0 \
#     --with onnx-ir==1.2.0 python -m scripts.build_masking_model    trains it, in data/models
# uv run python -m scripts.build_masking_model --publish             sends the trained one to the configured bucket

import argparse
import hashlib
import json
import random
import tempfile
from pathlib import Path

import httpx

from lib.masking.files import FILES, FOLDER, sha256
from lib.masking.names import heading
from lib.masking.ticket import pieces
from scripts.masking_tickets import training_tickets
from web import config, s3

ORIGIN = "https://huggingface.co/Jean-Baptiste/camembert-ner/resolve/ef35fe7767c1dad71f5c853838cdd80d0b3441ed"
ORIGIN_FILES = {
    "model.safetensors": "decc811bc764b0e94f1adc16b37a127300201eb8b5e4b733a89185d68b9d81c9",
    "config.json": "17ec2dd3a642bfc839f3f94bd5ba2e996700aa69b06b3937b0e80b458b962207",
    "sentencepiece.bpe.model": "988bc5a00281c6d210a5d34bd143d0363741a432fefe741bf71e61b1869d4314",
    "special_tokens_map.json": "645708b160268d79dbc31bc05bc93f77fda8dfd45dc806b5c3a86e17cfcc5a7a",  # gitleaks:allow
    "tokenizer_config.json": "a47e711439fb76c78b60929e8baa3a487a36b476c01886934d5dd2ec5d0c8f8f",  # gitleaks:allow
}
# Why: torch, transformers and onnx, imported below where they serve, are given by the command above; the application
# has none of them. Another version, another processor or another training ticket gives another hash.
# In the order of the ranks lib/masking/names.py reads.
LABELS = ["O", "USA", "PRO", "ADR"]
LABEL_OF = {("U", "nom"): 1, ("P", "nom"): 2, ("U", "adresse"): 3}


def download(name: str, expected: str, folder: Path) -> None:
    digest = hashlib.sha256()
    with (
        httpx.stream("GET", f"{ORIGIN}/{name}", follow_redirects=True, timeout=60) as response,
        (folder / name).open("wb") as file,
    ):
        response.raise_for_status()
        for chunk in response.iter_bytes():
            digest.update(chunk)
            file.write(chunk)
    if digest.hexdigest() != expected:
        raise SystemExit(f"{name} : ce n'est pas le fichier attendu de l'origine")


def examples(tokenizer, rng: random.Random) -> list[tuple[list[int], list[int]]]:
    """The tickets cut and introduced as the masking process does, with the label of each token."""
    found = []
    for ticket in training_tickets():
        # Why: 40 % of real tickets do not say who their requester is.
        kind = None if rng.random() < 0.35 else ticket["requester"][2]
        for zone in ticket["zones"]:
            if zone["kind"] not in ("subject", "message"):
                continue
            front = heading(zone["author"], kind)
            for offset, piece in pieces(zone["text"]):
                encoded = tokenizer(front + piece, truncation=True, max_length=320, return_offsets_mapping=True)
                labels = []
                for start, end in encoded["offset_mapping"]:
                    if end <= max(start, len(front)):
                        labels.append(-100)
                        continue
                    place = max(start - len(front), 0) + offset, end - len(front) + offset
                    known = [
                        LABEL_OF.get((who[0], what), 0)
                        for a, b, who, what in zone["truth"]
                        if a < place[1] and place[0] < b
                    ]
                    labels.append(max(known, default=0))
                if max(labels) > 0 or rng.random() < 0.35:
                    found.append((encoded["input_ids"], labels))
    return sorted(found, key=lambda example: len(example[0]))


def train(origin: Path, built: Path) -> None:
    """Two passes over the upper half of the network, on the processor: a graphics chip gives other weights each time."""
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer

    torch.manual_seed(7)
    torch.use_deterministic_algorithms(True)
    rng = random.Random(7)
    tokenizer = AutoTokenizer.from_pretrained(origin)
    model = AutoModelForTokenClassification.from_pretrained(
        origin,
        num_labels=len(LABELS),
        id2label=dict(enumerate(LABELS)),
        label2id={label: rank for rank, label in enumerate(LABELS)},
        ignore_mismatched_sizes=True,
        attn_implementation="eager",
    ).train()
    for name, weights in model.named_parameters():
        weights.requires_grad = not ("embeddings" in name or any(f"layer.{rank}." in name for rank in range(6)))
    learnt = [weights for weights in model.parameters() if weights.requires_grad]
    optimizer = torch.optim.AdamW(learnt, lr=3e-5, weight_decay=0.01)
    found = examples(tokenizer, rng)
    batches = [found[rank : rank + 8] for rank in range(0, len(found), 8)]
    steps = 2 * len(batches)
    for step in range(steps):
        if step % len(batches) == 0:
            rng.shuffle(batches)
        batch = batches[step % len(batches)]
        size = max(len(ids) for ids, _ in batch)
        ids = torch.tensor([ids + [tokenizer.pad_token_id] * (size - len(ids)) for ids, _ in batch])
        labels = torch.tensor([labels + [-100] * (size - len(labels)) for _, labels in batch])
        for group in optimizer.param_groups:
            group["lr"] = 3e-5 * (1 - step / steps)
        loss = model(input_ids=ids, attention_mask=(ids != tokenizer.pad_token_id).long(), labels=labels).loss
        loss.backward()
        torch.nn.utils.clip_grad_norm_(learnt, 1.0)
        optimizer.step()
        optimizer.zero_grad()
        if step % 50 == 0:
            print(f"{step}/{steps} {loss.item():.4f}", flush=True)
    model.eval()
    tokenizer.save_pretrained(built)
    export(model, built)


def export(model, built: Path) -> None:
    """One file for onnxruntime, its weights on 8 bits."""
    import onnx
    import torch
    from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer

    class Logits(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.model = model

        def forward(self, input_ids, attention_mask):
            return self.model(input_ids=input_ids, attention_mask=attention_mask).logits

    sample = torch.full((2, 16), 20)
    names = ["input_ids", "attention_mask"]
    torch.onnx.export(
        Logits(),
        (sample, torch.ones_like(sample)),
        str(built / "full.onnx"),
        input_names=names,
        output_names=["logits"],
        dynamic_axes={name: {0: "batch", 1: "tokens"} for name in (*names, "logits")},
        opset_version=17,
        dynamo=False,
    )
    # Why: only the weights are stored on 8 bits. quantize_dynamic also squeezes what flows between layers, once per
    # text on x86 but per word on ARM: measured on a Mac, it masked 4 points fewer names on a server.
    quantizer = MatMulNBitsQuantizer(
        onnx.load(built / "full.onnx"), bits=8, block_size=32, is_symmetric=False, accuracy_level=4
    )
    quantizer.process()
    quantizer.model.save_model_to_file(str(built / "model.onnx"))


def build() -> None:
    with tempfile.TemporaryDirectory() as folder:
        origin, built = Path(folder) / "origin", Path(folder) / "built"
        origin.mkdir()
        for name, expected in ORIGIN_FILES.items():
            download(name, expected, origin)
        train(origin, built)
        hashes = {name: sha256(built / name) for name in FILES}
        target = config.MODELS_DIR / FOLDER.replace(FILES["model.onnx"][:12], hashes["model.onnx"][:12])
        target.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            (target / name).write_bytes((built / name).read_bytes())
    print(f"Modèle installé dans {target}.")
    if hashes != FILES:
        print(
            f"Il diffère de celui que l'application attend. Pour l'adopter, lib/masking/files.py : {json.dumps(hashes)}"
        )


def publish() -> None:
    for name, expected in FILES.items():
        path = config.MODELS_DIR / FOLDER / name
        if not path.exists() or sha256(path) != expected:
            raise SystemExit(f"{path} : absent, ou différent du fichier épinglé")
        if not s3.models.upload(f"{FOLDER}/{name}", path.read_bytes()):
            raise SystemExit(f"{name} : dépôt refusé par le bucket {config.S3_BUCKET}")
    print(f"Modèle {FOLDER} publié dans {config.S3_BUCKET}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="dépose le modèle entraîné dans le bucket S3 configuré")
    if parser.parse_args().publish:
        publish()
    else:
        build()


if __name__ == "__main__":
    main()
