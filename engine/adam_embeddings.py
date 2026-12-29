"""Isolated MiniLM worker. No network operations during encoding."""
import json
import os
from pathlib import Path
import sys


def main():
    os.environ.update(HF_HUB_DISABLE_TELEMETRY="1",HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
                      HF_HUB_DISABLE_XET="1",TOKENIZERS_PARALLELISM="false",OMP_NUM_THREADS="1")
    target=Path(sys.argv[2])
    if sys.argv[1]=="download":
        from huggingface_hub import hf_hub_download
        import shutil
        for name in json.load(sys.stdin):
            source=hf_hub_download(repo_id="sentence-transformers/all-MiniLM-L6-v2",
                revision="c9745ed1d9f207416be6d2e6f8de32d1f16199bf",filename=name,token=False)
            dest=target/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,dest)
        return
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1")
    from sentence_transformers import SentenceTransformer
    model=SentenceTransformer(str(target),device="cpu",local_files_only=True,trust_remote_code=False,
                              model_kwargs={"use_safetensors":True})
    data=model.encode(json.load(sys.stdin),batch_size=8,normalize_embeddings=True,show_progress_bar=False)
    json.dump(data.tolist(),sys.stdout,allow_nan=False)


if __name__=="__main__":
    main()
