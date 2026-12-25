"""Export fixed text prototypes and the OpenAI CLIP image tower for local ROI ranking."""
import hashlib
from pathlib import Path
import urllib.request

import clip
import torch
import torch.nn.functional as F

ROOT=Path("data/care_research")
DIGEST="40d365715913c9da98579312b702a82c18be219cc2a73407c4526f58eba950af"
# Ordering is shared with meal_interactions.py. These are prompts, not expert labels.
PROMPTS=[
    ["empty hands", "a person in bed wearing a bib, no object near the mouth", "a face without a utensil"],
    ["a spoon feeding a patient", "a spoon held to a person's mouth", "a hand holding a spoon"],
    ["drinking water from a cup", "a hand holding a water bottle or glass", "a cup at the lips"],
    ["wiping the mouth with a white napkin","a hand holding a white washcloth", "a tissue wiping a face"],
    ["a small bowl held in two hands","a metal bowl next to a patient's chin", "a hand carrying a bowl"],
    ["a pair of chopsticks held in the hand","a hand holding a cotton swab", "a thin stick touching the lips"],
    ["adjusting a white bib or blanket","a hand touching the face","wearing a white scarf"],
]


class Region(torch.nn.Module):
    def __init__(self,model):
        super().__init__()
        self.visual=model.visual
        prompts=clip.tokenize(["a close-up photo of "+s for group in PROMPTS for s in group])
        text=F.normalize(model.encode_text(prompts),dim=1).reshape(len(PROMPTS),3,-1).mean(1)
        self.register_buffer("vectors",F.normalize(text,dim=1).T.contiguous())

    def forward(self,x):
        return F.normalize(self.visual(x),dim=1)@self.vectors*100


if __name__=="__main__":
    ROOT.mkdir(parents=True,exist_ok=True)
    path=ROOT/"ViT-B-32.pt"
    if not path.exists():
        url=f"https://openaipublic.azureedge.net/clip/models/{DIGEST}/ViT-B-32.pt"
        urllib.request.urlretrieve(url,path)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=DIGEST:
        raise ValueError("CLIP file checksum mismatch")
    torch.set_num_threads(4)
    with torch.no_grad():
        model=clip.load(str(path),device="cpu",jit=False)[0].eval()
        roi=Region(model).eval()
        torch.onnx.export(roi,torch.zeros(1,3,224,224),str(ROOT/"meal_region.onnx"),
                          input_names=["crop"],output_names=["similarity"],opset_version=17)
        print("exported",flush=True)
