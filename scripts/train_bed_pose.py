"""Dual role heatmaps on the research subset. Requires PyTorch, torchvision, onnx and CUDA."""
import time
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
from torchvision.models import resnet34, ResNet34_Weights
from scripts.bed_data import OUT, VAL, TEST, W,H

def block(i,o):
    return nn.Sequential(nn.Conv2d(i,o,3,1,1,bias=False),nn.BatchNorm2d(o),nn.ReLU())

class Heatmap(nn.Module):
    def __init__(self):
        super().__init__()
        net=resnet34(weights=ResNet34_Weights.DEFAULT)
        self.base=nn.Sequential(*list(net.children())[:5]).requires_grad_(False)
        self.b=net.layer2
        self.c=net.layer3
        self.top=nn.Sequential(block(256,128),block(128,80))
        self.mid=nn.Sequential(block(80+128,96),block(96,48))
        self.last=nn.Sequential(block(48+64,64),block(64,32),nn.Conv2d(32,10,1))
        nn.init.constant_(self.last[-1].bias, -2.5)
    def forward(self,x):
        a=self.base(x)
        b=self.b(a)
        c=self.top(self.c(b))
        d=self.mid(torch.cat([b,F.interpolate(c,scale_factor=2)],1))
        return self.last(torch.cat([a,F.interpolate(d,scale_factor=2)],1)).sigmoid()

def transform(x,xy,train):
    x=x.permute(0,3,1,2).float().flip(1)/255
    ok=(xy>0).all(2)
    if train:
        def rand(shape):
            return torch.rand(shape,device=x.device)*2-1
        n=x.shape[0]
        ang=rand(n)*.29
        flip=torch.sign(rand(n))
        scale=1+rand(n)*.17
        a,b=ang.cos()*scale,ang.sin()*scale
        mat=torch.stack([a*flip,-b*flip,b,a],1).reshape(-1,2,2)
        bias=rand((n,2,1))*.16
        grid=F.affine_grid(torch.cat([mat,bias],2),x.shape,align_corners=False)
        x=F.grid_sample(x,grid,align_corners=False,padding_mode='border')
        xy=(((xy*2-1)-bias.transpose(1,2))@mat/scale[:,None,None].square()+1)*.5
        x=(x*(1+rand((n,1,1,1))*.35)+rand((n,3,1,1))*.1).clamp(0,1)
        # Short synthetic occluders cover some limbs without erasing the full bed.
        occ=(grid-rand((n,1,1,2))).abs()
        x=x.masked_fill(((occ[...,0]<.10)&(occ[...,1]<.21))[:,None],.4)
    x=(x-x.new_tensor([.485,.456,.406])[None,:,None,None])/.225
    return x,xy,ok & (xy>0).all(2)& (xy<1).all(2)

def train(epochs=12):
    torch.manual_seed(29)
    torch.set_num_threads(3)
    torch.backends.cudnn.allow_tf32=True
    model=Heatmap().to("cuda",memory_format=torch.channels_last)
    with np.load(OUT/'bed_train.npz') as data:
        ids=data['ids']
        assert not set(ids)&TEST
        images=torch.from_numpy(data['frames']).cuda()
        coords=torch.from_numpy(data['coords']).cuda()
    train_ix=torch.tensor(np.flatnonzero(~np.isin(ids,list(VAL))),device='cuda')
    val_ix=torch.tensor(np.flatnonzero(np.isin(ids,list(VAL)))[::3],device='cuda')
    print(len(train_ix),len(val_ix),flush=True)
    optimizer=torch.optim.AdamW([dict(params=list(model.b.parameters())+list(model.c.parameters()),lr=.00022),
                                 dict(params=list(model.top.parameters())+list(model.mid.parameters())+
                                             list(model.last.parameters()),lr=.0017)],weight_decay=.01)
    decay=torch.optim.lr_scheduler.CosineAnnealingLR(optimizer,epochs,eta_min=.00002)
    scaler=torch.amp.GradScaler('cuda')
    yy,xx=torch.meshgrid(torch.arange(H//4,device="cuda"),torch.arange(W//4,device="cuda"),indexing="ij")
    grid=torch.stack((xx,yy),-1).float()+.5
    sizes=coords.new_tensor([W//4,H//4])
    best=1e5
    for ep in range(epochs):
        since=time.monotonic()
        model.train()
        model.base.eval()
        for ix in train_ix[torch.randperm(len(train_ix),device='cuda')].split(32):
            x,pts,mask=transform(images[ix],coords[ix],True)
            sq=((pts[:,:,None,None]*sizes-grid)**2).sum(-1)
            y=torch.exp(-sq/3.6)
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast("cuda",dtype=torch.float16):
                p=model(x)
            loss=(((p.float()-y)**2)*(1+12*y)*mask[:,:,None,None]).mean()*30
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
        decay.step()
        model.eval()
        scores=[]
        with torch.no_grad():
            for ix in val_ix.split(32):
                x,pts,mask=transform(images[ix],coords[ix],False)
                with torch.autocast('cuda',dtype=torch.float16):
                    pred=model(x).flatten(2)
                xy=grid.view(-1,2)[pred.argmax(2)]
                scores.append((xy-pts*sizes).norm(dim=-1).masked_fill(~mask,float('nan'))*4)
        err=torch.cat(scores).nanmean(0).cpu().numpy()
        metric=err[:5].mean()
        print(ep,round(time.monotonic()-since,1),err.round(1),flush=True)
        if metric<best:
            best=metric
            torch.save(model.state_dict(),OUT/'bed_best.pt')
    model.load_state_dict(torch.load(OUT/'bed_best.pt',weights_only=True))
    model.cpu().eval()
    torch.onnx.export(model,torch.zeros(1,3,H,W),str(OUT/'bed.onnx'),opset_version=17,
                      input_names=['rgb'],output_names=['heatmaps'])
if __name__=='__main__':
    train()
