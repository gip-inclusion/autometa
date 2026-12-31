"""Rebuilds the masking name model from its public origin, checks its pinned hash, then puts it in our bucket or on disk."""

# uv run --with onnx==1.24.0 --with onnx-ir==1.2.0 --with transformers==5.27.1 --with sentencepiece==0.2.3 \
#     python -m scripts.build_masking_model [--publish]

import argparse
import hashlib
import shutil
import tempfile
from pathlib import Path

import httpx
import onnx
from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer
from transformers import AutoTokenizer

from lib.masking.files import FILES, FOLDER, sha256
from web import config, s3

ORIGIN = "https://huggingface.co/Jean-Baptiste/camembert-ner/resolve/ef35fe7767c1dad71f5c853838cdd80d0b3441ed"
ORIGIN_FILES = {
    "model.onnx": "c9dfa2ec9e0bfad82d606782ba3e0ab94c001c46481514e0658fc20a624845c5",
    "config.json": "17ec2dd3a642bfc839f3f94bd5ba2e996700aa69b06b3937b0e80b458b962207",
    "sentencepiece.bpe.model": "988bc5a00281c6d210a5d34bd143d0363741a432fefe741bf71e61b1869d4314",
    "special_tokens_map.json": "645708b160268d79dbc31bc05bc93f77fda8dfd45dc806b5c3a86e17cfcc5a7a",  # gitleaks:allow
    "tokenizer_config.json": "a47e711439fb76c78b60929e8baa3a487a36b476c01886934d5dd2ec5d0c8f8f",  # gitleaks:allow
}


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


def build(folder: Path) -> Path:
    origin, built = folder / "origin", folder / "built"
    origin.mkdir()
    for name, expected in ORIGIN_FILES.items():
        download(name, expected, origin)
    AutoTokenizer.from_pretrained(origin).save_pretrained(built)
    # Why: only the weights are stored on 8 bits. quantize_dynamic also squeezes what flows between layers, once per
    # text on x86 but per word on ARM: measured on a Mac, it masked 4 points fewer names on a server.
    quantizer = MatMulNBitsQuantizer(
        onnx.load(origin / "model.onnx"), bits=8, block_size=32, is_symmetric=False, accuracy_level=4
    )
    quantizer.process()
    quantizer.model.save_model_to_file(str(built / "model.onnx"))
    for name, expected in FILES.items():
        if sha256(built / name) != expected:
            raise SystemExit(f"{name} : reconstruit, mais différent du fichier épinglé (versions des outils ?)")
    return built


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="dépose le modèle dans le bucket S3 configuré")
    publish = parser.parse_args().publish
    with tempfile.TemporaryDirectory() as folder:
        built = build(Path(folder))
        for name in FILES:
            if publish:
                if not s3.models.upload(f"{FOLDER}/{name}", (built / name).read_bytes()):
                    raise SystemExit(f"{name} : dépôt refusé par le bucket {config.S3_BUCKET}")
                continue
            target = config.MODELS_DIR / FOLDER / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(built / name, target)
    print(f"Modèle {FOLDER} {'publié dans ' + str(config.S3_BUCKET) if publish else 'installé dans data/models'}.")


if __name__ == "__main__":
    main()
