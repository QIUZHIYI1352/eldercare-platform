"""Four-node ST-GCN with two MS-TCN stages. Export per-time-step logits, not grades."""
from pathlib import Path
import json
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

OUT=Path("data/care_research")


class Graph(nn.Module):
    def __init__(self,i,o,adj):
        super().__init__()
        self.register_buffer("adj",adj)
        self.path=nn.Sequential(nn.Conv2d(i*2,o,1),nn.BatchNorm2d(o),nn.ReLU(),
                                nn.Conv2d(o,o,(5,1),padding=(2,0)),nn.BatchNorm2d(o),nn.ReLU())

    def forward(self,x):
        return self.path(torch.cat([x,x@self.adj],1))


class Stage(nn.Module):
    def __init__(self,i,n):
        super().__init__()
        self.enter=nn.Conv1d(i,32,1)
        self.layers=nn.ModuleList([nn.Sequential(nn.Conv1d(32,32,3,padding=d,dilation=d),
                                      nn.ReLU(),nn.Conv1d(32,32,1),nn.Dropout(.25)) for d in (1,2,4,8)])
        self.exit=nn.Conv1d(32,n,1)

    def forward(self,x):
        f=self.enter(x)
        for layer in self.layers:
            f=f+layer(f)
        return self.exit(f)


class ActionGraph(nn.Module):
    def __init__(self,domain,n):
        super().__init__()
        adj=torch.zeros(4,4)
        for a,b in ([(0,1),(0,2),(1,3),(2,3)] if domain=="bed" else
                    [(0,2),(0,3),(1,2),(1,3),(2,3)]):
            adj[a,b]=adj[b,a]=1
        adj/=adj.sum(0)
        self.gcn=nn.Sequential(Graph(4,24,adj),Graph(24,32,adj))
        self.spatial=nn.Conv1d(128,32,1)
        self.classifier=nn.Conv1d(32,n,1)
        self.seg=Stage(32,n)
        self.refine=Stage(n,n)

    def forward(self,x):
        h=self.gcn(x).transpose(2,3).flatten(1,2)
        f=F.relu(self.spatial(h))
        coarse=self.seg(f)
        return self.classifier(f),coarse,self.refine(coarse.softmax(1))


def metrics(y,p,n):
    scores=[]
    for k in range(1,n):
        tp=int(((y==k)&(p==k)).sum())
        fp=int(((y>=0)&(y!=k)&(p==k)).sum())
        fn=int(((y==k)&(p!=k)).sum())
        scores.append(dict(tp=tp,fp=fp,fn=fn,f1=round(2*tp/max(1,2*tp+fp+fn),4)))
    return scores


def train(name,n):
    torch.manual_seed(184)
    with np.load(OUT/("motion_"+name+".npz")) as d:
        x=torch.from_numpy(d["x"]).float().cuda()
        y=torch.from_numpy(d["y"]).long().cuda()
        splits=d["s"]
        groups=d["g"]
    train,val,test=[np.flatnonzero(splits==i) for i in range(3)]
    model=ActionGraph(name,n).cuda()
    opt=torch.optim.AdamW(model.parameters(),lr=.002,weight_decay=.002)
    counts=torch.bincount(y[train].flatten().clamp(min=0))
    weights=(counts[0]/counts.float()).sqrt().clamp(max=7)
    best=-1
    for epoch in range(22):
        model.train()
        for ix in torch.tensor(train,device=x.device)[torch.randperm(len(train),device=x.device)].split(96):
            batch=x[ix].clone()
            batch[:,0::2]*=(torch.randint(0,2,(len(ix),1,1,1),device=x.device)*2-1)
            batch+=torch.randn_like(batch)*.012
            true=y[ix]
            loss=0
            for out in model(batch):
                loss=loss+F.cross_entropy(out,true,weight=weights)
                prob=out.log_softmax(1)
                diff=(prob[:,:,1:]-prob[:,:,:-1].detach()).square().clamp(max=16)
                loss=loss+.12*(diff*(true[:,None,1:]>=0)).mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        model.eval()
        with torch.no_grad():
            result=metrics(y[val],model(x[val])[-1].argmax(1),n)
        score=sum(r["f1"] for r in result)
        if score>best:
            best=score
            report=dict(epoch=epoch+1,val=result)
            torch.save(model.state_dict(),OUT/("stgcn_"+name+".pt"))
    model.load_state_dict(torch.load(OUT/("stgcn_"+name+".pt"),weights_only=True))
    model.eval()
    with torch.no_grad():
        for tag,ix in [("test",test),("orc",test[np.char.startswith(groups[test],"OT")])]:
            if not len(ix):
                continue
            g,_,m=model(x[ix])
            report[tag]=dict(gcn=metrics(y[ix],g.argmax(1),n),tcn=metrics(y[ix],m.argmax(1),n))
    print(name,report,flush=True)
    torch.onnx.export(model.cpu(),torch.zeros(1,4,48,4),str(OUT/("stgcn_"+name+".onnx")),
                      opset_version=17,input_names=["skeleton"],output_names=["graph","coarse","segment"])
    return report


if __name__=="__main__":
    torch.set_num_threads(2)
    reports={name:train(name,n) for name,n in [("bed",3),("meal",2)]}
    (OUT/"graph_metrics.json").write_text(json.dumps(reports,indent=2))
