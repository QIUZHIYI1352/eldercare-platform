/* 复核独立于正式评分。原片回放使用本地临时 URL。 */
const CareReview = {
  stop() { this.controller?.abort(); },
  dispose() {
    this.stop();
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = null;
  },
  mount(app, processes) {
    this.dispose();
    const root = document.getElementById("care-review");
    if (!root) return;
    root.innerHTML = `
      <div class="card-head"><h3>双人动作复核</h3><span class="tag tag-gray">试用 · 不计入成绩</span></div>
      <div style="display:flex;gap:14px;align-items:end;flex-wrap:wrap">
        <label>护理流程<select id="cr-process"></select></label>
        <label>护理员服装<select id="cr-uniform"><option value="dark">较深色</option><option value="light">较浅色</option></select></label>
        <label>采集方式<select id="cr-mode"><option value="file">上传 MP4</option><option value="camera">服务器摄像头 0</option></select></label>
        <input id="cr-file" type="file" accept="video/mp4,.mp4" style="max-width:260px">
        <button class="btn btn-primary" id="cr-start">开始识别</button>
        <button class="btn" id="cr-stop" disabled>停止</button>
      </div>
      <p style="color:var(--muted);margin:12px 0">请使用经授权的实训素材，保持两人服装明暗分明。视频会传至本平台服务器，处理结束后删除临时文件。上限 128 MB、10 分钟。</p>
      <div style="display:flex;flex-wrap:wrap;gap:16px">
        <div id="cr-screen" style="flex:1 1 340px;max-width:620px" hidden>
          <img alt="双人骨架预览" id="cr-preview" style="width:100%;border-radius:10px" hidden>
          <video id="cr-video" controls playsinline style="width:100%;border-radius:10px" hidden></video>
        </div>
        <div style="flex:1 1 320px">
          <p id="cr-status" role="status">选择进食护理流程，上传视频后可按时间点复看。</p>
          <p id="cr-current" style="margin:10px 0"></p>
          <div id="cr-steps"></div>
          <div id="cr-events" style="max-height:325px;overflow:auto"></div>
        </div>
      </div>`;
    const el = id => root.querySelector("#cr-" + id);
    for (const p of processes) el("process").add(new Option(p.name, p.id));
    const feeding = processes.find(p => p.name === "协助老年人进食护理操作");
    if (feeding) el("process").value = feeding.id;
    const video = el("video"), preview = el("preview");
    const status = el("status"), current = el("current"), list = el("events");
    const clear = () => {
      video.pause();
      video.removeAttribute("src");
      video.load();
      this.dispose();
      preview.hidden = video.hidden = el("screen").hidden = true;
      el("file").hidden = el("mode").value !== "file";
      current.textContent = list.textContent = el("steps").textContent = "";
      status.textContent = "准备就绪";
    };
    for (const id of ["mode", "file", "uniform", "process"]) el(id).onchange = clear;
    el("stop").onclick = () => this.stop();
    el("start").onclick = async () => {
      const mode = el("mode").value, file = el("file").files[0];
      const process = processes.find(p => p.id === el("process").value);
      if (app.state.monSession) { status.textContent = "请先结束原有采集会话"; return; }
      if (!process?.steps?.length) { status.textContent = "请选择有步骤的流程"; return; }
      if (mode === "file" && (!file || file.size > 128*1024*1024)) {
        status.textContent = "请选择 128 MB 以内的 MP4 文件"; return;
      }
      clear();
      const controller = this.controller = new AbortController();
      const lock = busy => {
        for (const k of ["start", "process", "mode", "uniform", "file"]) el(k).disabled = busy;
        el("stop").disabled = !busy;
      };
      lock(true);
      status.textContent = mode === "file" ? "正在上传并加载姿态模型…" : "正在连接服务器摄像头…";
      const describe = e => {
        const names = process.steps.filter(s => e.orders.includes(s.order)).map(s => s.order + " " + s.name);
        return (e.interaction?.title || e.label) + (names.length ? " · 候选 " + names.join(" / ") : " · 仅供观察");
      };
      const showEvents = (events, replay) => {
        list.replaceChildren();
        for (const e of events) {
          const row = document.createElement("div");
          row.style.cssText = "padding:10px 0;border-top:1px solid var(--border,#eee);line-height:1.6";
          const time = document.createElement(replay ? "button" : "span");
          time.textContent = e.start.toFixed(2) + "–" + e.end.toFixed(2) + " 秒";
          if (replay) {
            time.className = "btn btn-sm";
            time.onclick = () => {
              video.currentTime = Math.max(0, e.start - .6);
              video.play().catch(() => { status.textContent = "请点击播放器播放，或检查浏览器是否支持该编码"; });
            };
          }
          const detail = document.createElement("div");
          detail.style.color = "var(--muted)";
          detail.textContent = (Number.isFinite(e.trigger)?"提醒于 "+e.trigger+" 秒 · ":"")+e.detail;
          row.append(time, "  " + describe(e), detail);
          list.append(row);
        }
      };
      let done = false;
      const render = s => {
        if (s.error) throw new Error(s.error);
        if (!s.done) {
          el("screen").hidden = preview.hidden = false;
          if (s.preview) preview.src = "data:image/jpeg;base64," + s.preview;
          status.textContent = s.time + (s.duration ? " / " + s.duration : "") + " 秒 · " + s.note;
          current.textContent = s.current.map(describe).join("；") || "当前没有足够的动作证据";
          showEvents(s.recent.slice().reverse(), false);
          return;
        }
        done = true;
        status.textContent = "采样 " + s.samples + " 帧 · 锁定护理员 " + s.caregivers + " 帧 · 双人可用 " + s.pairs + " 帧";
        if (s.bed_tracking) status.textContent += " · 床旁双人定位 "+s.bed_tracking.paired+" 帧（可能与通用检测重叠）";
        if (s.bed_tracking?.partial) status.textContent += " · 部分遮挡保留轨迹 "+s.bed_tracking.partial+" 帧（不计动作）";
        if (s.fusion) status.textContent += " · 协同时序线索 "+s.fusion.total_segments+" 段（不计分）";
        const models = {roll:"翻身", lift:"坐起", mouth:"手口接近"};
        for(const [k,n] of Object.entries(s.model_windows||{})) {
          status.textContent += " · "+models[k]+(n?" "+n+" 个有效窗口":" 轨迹不足");
        }
        const extra = (s.fusion?.interactions?.replay || []).map(e=>({...e,orders:[]}));
        const events = s.events.concat(extra).sort((a,b) => a.start - b.start);
        if (mode === "file") {
          preview.hidden = true;
          el("screen").hidden = video.hidden = false;
          video.src = this.url = URL.createObjectURL(file);
          video.ontimeupdate = () => {
            const now = events.filter(e => video.currentTime >= e.start && video.currentTime <= e.end);
            current.textContent = now.map(describe).join("；") || "当前片段无明确候选";
          };
        }
        current.textContent = events.length ? "请核对动作目的和实际接触，候选不代表已完成。" : "未提取到有效动作，请检查机位、遮挡和服装设置。";
        const shared = events.filter(e => e.orders.length > 1);
        for (const step of process.steps) {
          const line = document.createElement("p");
          const n = events.filter(e => e.orders.length === 1 && e.orders.includes(step.order)).length;
          const note = s.groups.manual?.includes(step.order) ? "本模式暂不支持，需人工核对" :
            n ? n + " 段候选，待复核" : shared.some(e => e.orders.includes(step.order)) ? "未能区分" : "证据不足";
          line.textContent = step.order + " " + step.name + " · " + note;
          el("steps").append(line);
        }
        if (shared.length) {
          const line = document.createElement("p");
          line.textContent = "共 " + shared.length + " 段动作可能对应多个步骤，仅列作线索，不重复计数。";
          el("steps").append(line);
        }
        showEvents(events, mode === "file");
      };
      try {
        const params = new URLSearchParams({process_id:process.id, mode, uniform:el("uniform").value});
        const headers = {Authorization: "Bearer " + app.state.token};
        if (mode === "file") headers["Content-Type"] = "video/mp4";
        const res = await fetch("/api/assessment/review?" + params, {
          method:"POST", headers, body:mode === "file" ? file : null, signal:controller.signal
        });
        if (res.status === 401) { app.forceLogout(); return; }
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "无法启动识别");
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = "";
        while (true) {
          const part = await reader.read();
          if (part.done || controller.signal.aborted) break;
          const lines = (buffer + part.value).split("\n");
          buffer = lines.pop();
          for (const line of lines) if (line.trim()) render(JSON.parse(line));
        }
        if (!done) throw new Error("识别中断，请重试");
      } catch (err) {
        status.textContent = controller.signal.aborted ? "已停止，当前显示部分结果" : err.message;
        controller.abort();
      } finally {
        lock(false);
        if (this.controller === controller) this.controller = null;
      }
    };
  }
};
