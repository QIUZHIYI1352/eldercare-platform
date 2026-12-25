"""Train the secondary roll triage model on the publicly annotated RGB clips."""
from concurrent.futures import ThreadPoolExecutor

from backend.vision.bed_motion import cv2, gray, motion, features
from scripts.train_care import OUT, ROOT, np, json, re, labels, add, fit


def extract(file):
    match = re.fullmatch(r'(\d+)-\d+-(\d+)_(\d)_rgb', file.stem)
    if not match:
        return
    who = match[1]
    split = 'test' if who in {'10','13','16','20'} else 'val' if who in {'11','15'} else 'train'
    annotation = list(file.parent.glob(file.stem+'*.csv'))
    if len(annotation)!=1:
        return
    labs = list(labels(annotation[0]))
    if not labs:
        return
    cache = OUT/'flow'/(file.stem+'.npz')
    if cache.is_file():
        with np.load(cache, allow_pickle=False) as prior:
            times, rows = prior['times'], prior['rows']
    else:
        cap = cv2.VideoCapture(str(file))
        previous = None
        due, n, rows, times = 0, 0, [], []
        fps = cap.get(cv2.CAP_PROP_FPS)
        try:
            while cap.grab():
                t = n/fps
                n += 1
                if t+.0001 < due:
                    continue
                due += 1/6
                ok, image = cap.retrieve()
                if not ok:
                    return
                current = gray(image)
                if previous is not None:
                    times.append(t)
                    rows.append(motion(previous,current))
                previous = current
        finally:
            cap.release()
        rows, times = np.array(rows), np.array(times)
        np.savez_compressed(cache,rows=rows,times=times)
    if not len(times) or times[-1]+1 < max(z for a,z,r in labs):
        return
    ix=np.arange(0,len(rows)-17,2)[:,None]+np.arange(18)
    t=times[ix[:,8]]
    y=np.zeros(len(t),bool)
    valid=(t>=min(a for a,z,r in labs)) & (t<=max(z for a,z,r in labs))
    for a,z,r in labs:
        hit=(t>=a)&(t<z)
        if 'stuck' in r.lower() or 'partialroll' in r.lower():
            valid &= ~hit
        elif re.search(r'\broll_on_(?:side(?:_[lr])?|back)\b',r,re.I):
            y |= hit
    return split,'OT'+who,file.stem,features(rows[ix[valid]]),y[valid]


if __name__=='__main__':
    cv2.setNumThreads(1)
    (OUT/'flow').mkdir(exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        for result in pool.map(extract,sorted(ROOT.rglob('*.mp4'))):
            if result:
                add('roll',*result)
    model,report=fit('roll')
    (OUT/'motion.json').write_text(json.dumps(model,separators=(',',':')))
    (OUT/'motion_metrics.json').write_text(json.dumps(report,indent=2))
