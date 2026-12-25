"""Offline, noncommercial research. Run from the repository with python -m scripts.train_care.
Reads only public datasets in data/care_research. No local evaluation videos are used.
"""
import io
import zipfile
from scipy.spatial.transform import Rotation
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import average_precision_score
import pandas as pd
from backend.vision.trajectory_features import torso, reach, norm
from pathlib import Path
from collections import Counter
import numpy as np,csv,re,json
ROOT=Path('data/care_research/orc')

OUT = ROOT.parent
FEATURES = {'roll': [], 'lift': [], 'mouth': [], 'mouth_short': []}


def add(kind, split, subject, clip, x, y):
    keep = np.isfinite(x).all(axis=1)
    if keep.any():
        FEATURES[kind].append((split, subject, clip, x[keep], y[keep].astype(int)))


def labels(f):
    b = f.read_bytes()
    enc = 'utf-16' if b[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
    for row in csv.reader(b.decode(enc, errors='replace').splitlines()):
        if len(row) >= 8:
            try:
                a, z = float(row[1]), float(row[3])
            except ValueError:
                continue
            if 0 <= a < z:
                yield a, z, ' '.join(row[7:])


def orc():
    # Use the exact camera that was annotated. No assumption about GoPro clock offsets.
    for f in sorted(ROOT.rglob('*rgb*.csv')):
        m = re.fullmatch(r'(\d+)-\d+-(\d+)_(\d)_rgb.*', f.stem)
        if not m or int(m[2]) not in (1, 3, 4, 5, 6, 7, 8):
            continue
        who, task, cam = m.groups()
        pred = ROOT/'2D Annotations'/'Manikin'/('OT'+who)/('Task'+task)/('Cam'+cam)/'pred.json'
        labs = list(labels(f))
        if not pred.is_file() or not labs:
            continue
        raw = json.loads(pred.read_text('utf-8'))
        if max(z for a, z, r in labs) > len(raw)/15 + 1:
            continue
        joints = ('left shoulder', 'right shoulder', 'left pelvis', 'right pelvis')
        rows = np.array([[raw.get(f'{i:05}.jpg', {}).get(k) or [np.nan, np.nan]
                          for k in joints] for i in range(len(raw))])
        # 13 poses over 2s. Classify the central instant, with 1s of context on either side.
        ix = np.arange(0, len(raw)-30, 5)[:, None]+np.rint(np.arange(13)*2.5).astype(int)
        points = rows[ix]
        length = norm(points[:, :, :2].mean(2)-points[:, :, 2:].mean(2))
        ok = np.isfinite(points).all((1, 2, 3)) & (length.min(1) >= 25)
        ok &= (norm(np.diff(points, axis=1)).max((1, 2)) < .65*length.mean(1))
        if not ok.any():
            continue
        t = ix[ok, 6]/15
        rise, roll = torso(points[ok])
        split = 'test' if who in {'10','13','16','20'} else 'val' if who in {'11','15'} else 'train'
        for kind, x, regex in [('roll', roll, r'\broll_on_(?:side(?:_[lr])?|back)\b'),
                               ('lift', rise, r'\bsitup_inbed\b')]:
            positive = np.zeros(len(t), dtype=bool)
            unknown = np.zeros_like(positive)
            for a, z, tag in labs:
                hit = (t >= a) & (t < z)
                if re.search(regex, tag, re.I):
                    positive |= hit
                elif 'stuck' in tag.lower() or 'partialroll' in tag.lower():
                    unknown |= hit
            # Do not use unlabeled start/end material, stuck movements or partial turns.
            keep = ~unknown & (t >= min(r[0] for r in labs)) & (t <= max(r[1] for r in labs))
            add(kind, split, 'OT'+who, f.stem, x[keep], positive[keep])


def bvh(path):
    # HHI-Assist uses Z-X-Y intrinsic rotations and root translation in metres.
    header, body = path.read_text().split('MOTION')
    lines = [r.strip() for r in body.splitlines() if r.strip()]
    step = float(lines[1].split()[-1])
    data = np.loadtxt(io.StringIO('\n'.join(lines[2:])))
    assert len(data) == int(lines[0].split()[-1])
    data = data[np.rint(np.arange(0, len(data)-1, 1/(6*step))).astype(int)]
    stack, joints, pending, offset, col = [], {}, '', None, 0
    for raw in header.splitlines():
        line = raw.strip()
        if line.startswith(('JOINT ', 'ROOT ')):
            pending = re.split(r'[:_]', line.split()[-1])[-1]
        elif line == 'End Site':
            pending = '_tip'
        elif line == '{':
            stack.append(pending)
        elif line == '}':
            stack.pop()
        elif line.startswith('OFFSET '):
            offset = np.array(line.split()[1:], float)
        elif line.startswith('CHANNELS '):
            n = int(line.split()[1])
            assert line.split()[-3:] == ['Zrotation','Xrotation','Yrotation']
            rot = Rotation.from_euler('ZXY', data[:, col+n-3:col+n], degrees=True)
            if n == 6:
                pos = data[:, col:col+3]
            else:
                par, origin = joints[stack[-2]]
                pos = origin+par.apply(offset)
                rot = par*rot
            joints[stack[-1]] = rot, pos
            col += n
    assert col == data.shape[1]
    return np.stack([joints[k][1] for k in ('LeftArm','RightArm','LeftUpLeg','RightUpLeg')], axis=1)


def hhi():
    for path in sorted((OUT/'hhi').glob('*_*.bvh')):
        pair = path.stem.split('_')[0]
        split = 'test' if pair in {'KT-MA','SL-LPR'} else 'val' if pair == 'GR-JW' else 'train'
        xyz = bvh(path)
        # Only clip labels are supplied. Restrict weak positive windows to the rising phase.
        height = xyz[:, :2, 1].mean(1)-xyz[:, 2:, 1].mean(1)
        delta = height[12:]-height[:-12]
        if not len(delta) or delta.max() < .13:
            continue
        positive = delta > max(.10, .55*delta.max())
        keep = positive | (delta < .03)
        for azimuth in [0, 45, 90, 135]:
            angle = np.deg2rad(azimuth)
            xy = np.stack([xyz[..., 0]*np.cos(angle)+xyz[..., 2]*np.sin(angle), -xyz[..., 1]], axis=2)
            data = xy[np.arange(len(delta))[:, None]+np.arange(13)]
            widths = norm(data[:, :, :2].mean(2)-data[:, :, 2:].mean(2))
            valid = keep & (widths.min(1) >= .19)
            if not valid.any():
                continue
            x, _ = torso(data[valid])
            add('lift', split, pair, path.stem, x, positive[valid])


def eat():
    ed = OUT/'ed'
    people = {r['Video']:int(r['Pid']) for r in csv.DictReader((ed/'meta.csv').open())}
    with zipfile.ZipFile(ed/'True2D3D.zip') as z:
        for name in sorted(z.namelist()):
            clip = Path(name).stem
            if not name.startswith('True3D/') or clip not in people or not name.endswith('.csv'):
                continue
            pid = people[clip]
            split = 'test' if pid in {2, 7, 12, 17, 22, 26} else 'val' if pid in {0, 5, 10, 15, 20, 25} else 'train'
            df = pd.read_csv(z.open(name), low_memory=False)
            if 'Action' not in df or len(df) < 40:
                continue
            def project(key):
                xyz = df[[key+'_'+axis for axis in 'xyz']].to_numpy(float)
                return xyz[:, :2]*[1, -1]/np.where(xyz[:, 2:] > .1, xyz[:, 2:], np.nan)
            head, left, right = [project(k) for k in ('head','Left-shoulder','Right-Shoulder')]
            wr = np.stack([project('Right-Wrist'), project('Left-Wrist')], axis=1)
            ix = np.arange(0, len(df)-30, 5)[:, None] + np.arange(0, 31, 5)
            # Select the same side for the whole window, even when hands cross.
            side = np.argmin(norm(wr[ix[:, -1]]-head[ix[:, -1], None]), axis=1)
            data = np.stack([head[ix], wr[ix, side[:, None]], left[ix], right[ix]], axis=2)
            width = norm(data[:, :, 2]-data[:, :, 3])
            valid = np.isfinite(data).all((1, 2, 3)) & (width.min(1) > .025)
            valid &= norm(np.diff(data, axis=1)).max((1, 2)) < 1.3*width.mean(1)
            action = df['Action'].astype(str).str.strip().str.lower().values[ix[:, -1]]
            positive = np.isin(action, ['move hand towards mouth','eat it'])
            valid &= ~np.isin(action, ['nan','no action','pose predictions',''])
            if valid.any():
                add('mouth', split, 'E'+str(pid), clip, reach(data[valid]), positive[valid])
                add('mouth_short', split, 'E'+str(pid), clip, reach(data[valid,-3:]), positive[valid])

def metrics(y, p, threshold):
    hits = p >= threshold
    tp, fp, fn = (int(x.sum()) for x in [hits & (y == 1), hits & (y == 0), ~hits & (y == 1)])
    return dict(tp=tp,fp=fp,fn=fn,precision=round(tp/max(1,tp+fp),4),
                recall=round(tp/max(1,tp+fn),4),f1=round(2*tp/max(1,2*tp+fp+fn),4))


def fit(kind):
    rows = FEATURES[kind]
    model = RandomForestClassifier(n_estimators=72, max_depth=8, min_samples_leaf=5,
                                   class_weight='balanced_subsample', random_state=88, n_jobs=4)
    report = {}
    for split in ('train', 'val', 'test'):
        group = [g for g in rows if g[0] == split]
        x = np.concatenate([g[3] for g in group])
        y = np.concatenate([g[4] for g in group])
        stats = dict(groups=sorted(set(g[1] for g in group)), clips=len(set(g[2] for g in group)),
                     windows=len(x), positives=int(y.sum()))
        report[split] = stats
        if split == 'train':
            assert 0 < y.sum() < len(y)
            model.fit(x,y)
            continue
        prob = model.predict_proba(x)[:, 1]
        if split == 'val':
            threshold = max([i/100 for i in range(30,99)], key=lambda t: metrics(y,prob,t)['f1'])
            # Conservative evidence tier chosen on validation only; never use this to auto-grade.
            candidates = [t/100 for t in range(round(threshold*100),101)
                          if metrics(y,prob,t/100)['precision'] >= .80 and metrics(y,prob,t/100)['tp'] >= 20]
            strong = min(candidates, default=1.01)
        stats.update(metrics(y,prob,threshold))
        stats['strict'] = metrics(y,prob,strong)
        stats['average_precision'] = round(float(average_precision_score(y,prob)),4)
        if kind == 'lift' and split == 'test':
            orc_mask = np.concatenate([np.repeat(g[1].startswith('OT'),len(g[4])) for g in group])
            stats['orc_only'] = metrics(y[orc_mask], prob[orc_mask], threshold)
            stats['hhi_only'] = metrics(y[~orc_mask], prob[~orc_mask], threshold)
    report['threshold'] = threshold
    report['strict_threshold'] = strong
    print(kind, threshold, strong, report['test']['strict'],flush=True)
    trees=[]
    for base in model.estimators_:
        tree=base.tree_
        weights=tree.value[:,0,:]
        probs=weights[:,1]/weights.sum(axis=1)
        nodes=[[int(i),float(t),int(a),int(b),round(float(p),7)] for i,t,a,b,p in
               zip(tree.feature,tree.threshold,tree.children_left,tree.children_right,probs)]
        trees.append(nodes)
    return {'threshold':threshold,'strict':strong,'trees':trees}, report


if __name__ == '__main__':
    print('Reading expert labels and motion files', flush=True)
    orc()
    hhi()
    eat()
    models, reports = {}, {}
    for kind in FEATURES:
        models[kind], reports[kind] = fit(kind)
    (OUT/'metrics.json').write_text(json.dumps(reports, indent=2))
    (OUT/'candidate.json').write_text(json.dumps({'schema':1, 'models':models}, separators=(',',':')))
