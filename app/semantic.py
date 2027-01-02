"""Local multilingual retrieval. Only job text and topic labels are embedded."""

import hashlib
from functools import lru_cache

import httpx

from .db import ROOT
from .matching import GROUPS

DIRECTORY = ROOT / "data"
MODEL = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/"
FILES = {
    "model.onnx": (
        "onnx/model_quantized.onnx",
        "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
}


def verify(path, checksum):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == checksum


def install(files=FILES, directory=DIRECTORY, base=MODEL):
    directory.mkdir(exist_ok=True, parents=True)
    for filename, (remote, checksum) in files.items():
        path = directory / filename
        if verify(path, checksum):
            continue
        part = path.with_suffix(".part")
        with httpx.stream(
            "GET", base + remote, follow_redirects=True, timeout=120
        ) as r:
            r.raise_for_status()
            with part.open("wb") as output:
                for chunk in r.iter_bytes():
                    output.write(chunk)
        if not verify(part, checksum):
            raise ValueError("AI model checksum mismatch")
        part.replace(path)


@lru_cache(maxsize=1)
def encoder():
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    if not all(
        verify(DIRECTORY / name, checksum) for name, (_, checksum) in FILES.items()
    ):
        raise RuntimeError("Run python -m app.semantic")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    model = ort.InferenceSession(
        str(DIRECTORY / "model.onnx"), options, providers=["CPUExecutionProvider"]
    )
    tokenizer = Tokenizer.from_file(str(DIRECTORY / "tokenizer.json")).compile()

    def embed(texts):
        seq = [tokenizer.encode(t[:650]).ids[:128] for t in texts]
        ids = np.ones((len(seq), max(map(len, seq))), dtype=np.int64)
        for idx, row in enumerate(seq):
            ids[idx, : len(row)] = row
        mask = (ids != 1).astype(np.int64)
        vectors = model.run(
            None,
            {
                "input_ids": ids,
                "attention_mask": mask,
                "token_type_ids": np.zeros_like(ids),
            },
        )[0]
        pooled = (vectors * mask[:, :, None]).sum(axis=1)
        return pooled / np.linalg.norm(pooled, axis=1, keepdims=True)

    anchors = {
        "CSE / IT": "Software engineer|Computer programmer|IT support specialist|Web developer|Network administrator|সফটওয়্যার প্রকৌশলী",
        "Finance / Accounting": "Accountant|Bank officer|Financial analyst|Internal auditor|হিসাবরক্ষক",
        "Business / Marketing": "Sales representative|Marketing executive|Business development officer|বিক্রয় প্রতিনিধি",
        "Education": "Lecturer at university|Teacher|Professor|শিক্ষক",
        "Health": "Doctor|Registered nurse|Hospital pharmacist|Public health officer|চিকিৎসক|নার্স",
        "Engineering": "Electrical engineer|Civil engineer|Mechanical engineer|প্রকৌশলী",
        "Human resources": "Human resources manager|HR officer|Administrative assistant|প্রশাসনিক কর্মকর্তা",
        "Agriculture": "Agriculture officer|Fisheries expert|Agronomist|কৃষি কর্মকর্তা",
        "Law": "Lawyer|Legal counsel|আইনজীবী",
        "Design / Media": "Graphic designer|Video editor|Reporter|Journalist|সাংবাদিক",
        "Social sciences": "Sociologist|Social worker|Economist|সমাজকর্মী",
        "Science": "Scientist|Laboratory chemist|Physicist|গবেষক",
        "Arts / Humanities": "Historian|Translator|Sculptor|Fine arts instructor|অনুবাদক|চারুশিল্পী",
        "Environment": "Environmental specialist|Climate analyst|Forestry officer|পরিবেশ বিশেষজ্ঞ",
        "Hospitality / Tourism": "Hotel manager|Tour guide|Restaurant chef|Travel agent|বাবুর্চি",
        "Skilled trades": "Maintenance technician|Electrician|Mechanic|Welder|কারিগর",
        "Transport / Security": "Delivery rider|Truck driver|Security guard|গাড়ি চালক|নিরাপত্তা প্রহরী",
        "Office support": "Receptionist|Office assistant|Data entry operator|অফিস সহায়ক|কম্পিউটার অপারেটর",
        "Textile / RMG": "Textile engineer|Garment merchandiser|Apparel production supervisor|পোশাক শিল্প|টেক্সটাইল প্রকৌশলী",
        "Operations": "Operations officer|Supply chain coordinator|Customer support agent|Logistics manager",
    }
    labels = [(group, title) for group in GROUPS for title in anchors[group].split("|")]
    return (
        embed,
        embed(["query: " + title for _, title in labels]),
        [group for group, _ in labels],
    )


def classify(texts):
    embed, topics, labels = encoder()
    for start in range(0, len(texts), 12):
        batch = embed(["query: " + t for t in texts[start : start + 12]])
        for row in batch @ topics.T:
            scores = {
                g: max(
                    float(v) for label, v in zip(labels, row, strict=True) if label == g
                )
                for g in GROUPS
            }
            yield sorted(scores.items(), key=lambda i: -i[1])[:2]


if __name__ == "__main__":
    install()
    print("Local multilingual model ready.")
