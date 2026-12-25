/* 三师实训。页面切换会释放视频流，轮询仅更新状态，不覆盖正在填写的内容。 */
const Studio = (() => {
  const $ = id => document.getElementById(id);
  const esc = v => App.esc(v);
  const api = (path, body) => App.api("/api/studio" + path, body ? "POST" : "GET", body);
  const names = {active:"进行中", submitted:"待复核", approved:"教师已通过", practice:"自主练习结束", ended:"已中止"};
  const signals = {manual:"人工核验", wash:"双腕往返", lift:"双人扶起轨迹", hands:"双方手腕接近", mouth:"手靠近口部", roll:"双人翻身轨迹"};
  const tracks = ["长期护理员", "养老护理员", "养老服务师"];
  const time = sec => new Date(sec*1000).toLocaleString("zh-CN",{hour12:false});
  let catalog, run, selected, page = 0, timer, stream, epoch = 0, activeTrack = 0;
  let loading = false, subscription, reconnect;
  async function watch() {
    const session = new AbortController();
    subscription = session;
    try {
      const res = await fetch("/api/studio/changes", {headers:{Authorization:"Bearer "+App.state.token},signal:session.signal});
      if(!res.ok) return;
      const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending="";
      while(true) {
        const {done,value}=await reader.read();
        if(done || session!==subscription) break;
        pending+=value;
        const messages=pending.split("\n\n");
        pending=messages.pop();
        if(messages.some(m=>m.startsWith("data:"))) refresh();
      }
    } catch(e) { /* 断线时仍有定时同步 */ }
    finally {
      if(session===subscription && !session.signal.aborted) reconnect=setTimeout(watch,1500);
    }
  }
  const stamp = id => esc(catalog.groups.find(g => g.id === id)?.name || (id ? "班级任务" : "自主练习"));
  const button = (text, fn, style="") => `<button class="btn ${style}" onclick="Studio.${fn}">${text}</button>`;
  let replayUrl;
  function clearReplay() {
    if (replayUrl) URL.revokeObjectURL(replayUrl);
    replayUrl = null;
    $("st-replay")?.replaceChildren();
  }
  function replayFile(file, events, extra=[]) {
    const panel = $("st-replay");
    if (!panel) return;
    clearReplay();
    const clips = events.filter(e => e.orders?.length || e.review_only).concat(extra.map(e=>({...e,reviewOnly:true})))
      .filter(e=>Number.isFinite(e.start) && Number.isFinite(e.end)).sort((a,b)=>a.start-b.start);
    if (!clips.length) {
      panel.textContent = "没有找到与课程关联的片段。请检查两人是否同时入镜、肩髋是否清楚，以及关键动作中途是否切镜。";
      return;
    }
    const video = document.createElement("video");
    video.controls = true;
    video.playsInline = true;
    video.preload = "metadata";
    replayUrl = URL.createObjectURL(file);
    video.src = replayUrl;
    const tip = document.createElement("p");
    tip.textContent = "回看本次原片 · 选择时间，从动作前 1 秒播放。" +
      (clips.some(e=>e.reviewOnly || e.review_only)?" 橙色为补充回看，不关联步骤。":"请核对动作目的与实际接触。");
    if (clips.some(e=>Number.isFinite(e.trigger) && e.trigger-e.start>3)) {
      tip.textContent += " 长片段可点“定位提醒”，从提醒前 2 秒播放。";
    }
    const buttons = document.createElement("div");
    buttons.className = "st-nav";
    const note = document.createElement("p");
    note.className = "st-tip";
    note.hidden = true;
    panel.append(tip, video, buttons, note);
    video.onerror = () => {
      note.hidden = false;
      note.textContent = "浏览器无法播放该编码，请按下方时间在本地播放器中核对。";
    };
    for (const e of clips) {
      const btn = document.createElement("button");
      btn.className = "btn btn-sm";
      if (e.reviewOnly || e.review_only) btn.classList.add("st-observe");
      btn.textContent = e.start + " 秒 · " + (e.interaction?.title || signals[e.kind] || e.label);
      function playAt(button, start) {
        for (const other of buttons.children) other.classList.toggle("st-selected", other === button);
        note.hidden = false;
        const items=e.interaction?.objects || [];
        note.textContent = e.start+"–"+e.end+" 秒 · "+
          (Number.isFinite(e.trigger)?"提醒时刻 "+e.trigger+" 秒 · ":"")+e.detail+
          (items.length?" · 手边检出 "+items.join("、"):"")+
          (e.review_only?" · 未匹配到有充分证据的步骤，仅回看。":"");
        video.currentTime = Math.max(0, start);
        video.play().catch(error => {
          if (error.name !== "AbortError") note.textContent += "。请点播放器播放键或用本地播放器核对。";
        });
      }
      btn.onclick = () => playAt(btn, e.start - 1);
      buttons.append(btn);
      if (Number.isFinite(e.trigger) && e.trigger-e.start>3) {
        const focus = document.createElement("button");
        focus.className = "btn btn-sm";
        focus.textContent = "定位提醒 · " + e.trigger + " 秒";
        focus.onclick = () => playAt(focus, e.trigger - 2);
        buttons.append(focus);
      }
    }
  }
  function stop() {
    clearReplay();
    stream?.abort();
    stream = null;
    if ($("st-preview")) {
      $("st-preview").removeAttribute("src");
      $("st-preview").hidden = true;
      $("st-video").textContent = "采集已停止";
    }
  }
  function dispose() {
    clearInterval(timer);
    clearTimeout(reconnect);
    subscription?.abort();
    stop();
    epoch++;
    loading = false;
    run = null;
    catalog = null;
  }
  function fail(e) {
    if ($("st-error")) $("st-error").textContent = e.message;
  }
  function shell() {
    $("content").innerHTML = '<main class="st"><div id="st-error" role="alert"></div><div id="st-body">正在加载…</div></main>';
  }
  async function home(offset=0) {
    dispose();
    shell();
    const id = epoch;
    page = offset;
    try {
      const data = await api("/catalog");
      if (id !== epoch) return;
      catalog = data;
      watch();
      $("st-body").innerHTML = `
        <header class="st-hero">
          <div><small>三师育老　/　智慧养老实训</small>
          <h2>${data.teacher ? "教学与复核" : "选择一项实训"}</h2>
          <p>${data.teacher ? "发布班级任务，查看现场提醒并给出复核意见。" : "按步骤提交自查，班级任务由教师复核。请只使用虚构案例。"}</p></div>
          <div class="st-nav">${data.teacher ? '<button class="btn" onclick="App.go(\'classes\')">班级管理</button>' : ""}
          <button class="btn" onclick="App.go('assessment')">动作对比</button></div>
        </header>
        <div id="st-assigned"></div>
        <div class="st-row"><h3>岗位练习</h3><small>教学草案 · 仅用于模拟</small></div>
        <div id="st-tabs" class="st-nav"></div><div id="st-cards" class="st-grid"></div>
        <section class="card"><div class="st-row"><h3>${data.teacher?"班级动态与个人试练":"我的实训记录"}</h3><small id="st-sync"></small></div>
        <div id="st-feed">正在同步…</div></section>`;
      tab(activeTrack);
      const assigned = data.lessons.map((l,i) => l.class_id ? card(l,i) : "").join("");
      if (assigned) $("st-assigned").innerHTML = `<h3>班级任务</h3><div class="st-grid">${assigned}</div>`;
      refresh();
      timer = setInterval(refresh, 3500);
    } catch(e) { if (id === epoch) fail(e); }
  }
  function card(l,i) {
    const mine = !l.class_id || !catalog.teacher;
    const video = l.steps.some(s => s.signal !== "manual" && (s.signal !== "roll" || catalog.bed_tracker || catalog.research_models?.includes("roll")));
    return `<article class="st-card">
      <small>${l.class_id ? stamp(l.class_id)+" · "+esc(l.id.slice(-5)) : l.track}　${l.steps.length} 步 · ${Math.ceil(l.steps.reduce((t,s)=>t+s.seconds,0)/60)} 分钟</small>
      <h3>${esc(l.title)}</h3><p>${esc(l.goal)}</p>
      <div class="st-nav">${mine ? button(video?"开始 · 可用视频":"开始实训","begin("+i+")","btn-primary") : ""}
      ${catalog.teacher ? button(l.class_id?"复制并发布":"配置发布","edit("+i+")") : ""}</div></article>`;
  }
  function tab(index) {
    activeTrack = index;
    $("st-tabs").innerHTML = tracks.map((t,i)=>button(t,"tab("+i+")",i===index?"st-selected":"")).join("");
    $("st-cards").innerHTML = catalog.lessons.map((l,i) => !l.class_id && l.track === tracks[index] ? card(l,i) : "").join("");
  }
  async function refresh() {
    if (loading) return;
    const id = epoch;
    loading = true;
    try {
      if (run) {
        const fresh = await api("/runs/"+run.id);
        if (id !== epoch) return;
        if (run.status !== fresh.status || JSON.stringify(run.answers)!==JSON.stringify(fresh.answers)) show(fresh);
        else if (run.revision!==fresh.revision) { run=fresh; status(); } else { run=fresh; const el=$("st-count").querySelector("small"); if(el) el.textContent=el.textContent.split(" 已用")[0]+" 已用 "+Math.max(0,run.server_time-run.since)+" 秒"; }
      } else {
        const {items} = await api("/runs?offset="+page);
        if (id !== epoch) return;
        $("st-sync").textContent = "已同步 " + new Date().toLocaleTimeString();
        $("st-feed").innerHTML = (items.map(r=>`<div class="st-record">
          <div><b>${esc(r.title)}</b>　${stamp(r.class_id)} · ${r.mine?"本人":"学员 "+esc(r.alias)}
          <p>${time(r.updated_at)} · ${esc(r.latest.kind)}　${esc(r.latest.note)}</p>
          ${warnings(r)}</div><div class="st-nav"><span>${names[r.status]}　${r.count}/${r.total}</span>
          ${button(r.mine?"打开":"复核","openRun('"+r.id+"')","btn-sm")}</div></div>`).join("") ||
          '<p>暂无记录。开始练习后，可在这里继续或查看过程。</p>') +
          (page ? button("上一页","home("+(page-30)+")") : "") + (items.length===30 ? button("下一页","home("+(page+30)+")") : "");
      }
      $("st-error").textContent="";
    } catch(e) { if(id===epoch) fail(e); }
    finally { if(id===epoch) loading=false; }
  }
  async function enter(request) {
    const id=epoch;
    try {
      const data=await request;
      if(id!==epoch) return;
      clearInterval(timer);
      epoch++;
      loading=false;
      show(data);
      subscription?.abort(); clearTimeout(reconnect); watch();
      timer=setInterval(refresh,2200);
      window.scrollTo(0,0);
    } catch(e) { if(id===epoch) fail(e); }
  }
  function begin(i) { enter(api("/runs",{lesson_id:catalog.lessons[i].id})); }
  function openRun(id) { enter(api("/runs/"+id)); }
  function warnings(r) {
    return r.alerts.map(a=>`<div class="st-warning">${esc(a.kind)} · ${esc(a.code)}　${esc(a.note)}</div>`).join("");
  }
  function show(r) {
    clearReplay();
    run=r;
    const l=r.lesson, active=r.status==="active";
    if(!active) stop();
    selected=l.steps.findIndex(s=>!r.answers[s.code]);
    if(selected<0) selected=0;
    $("st-body").innerHTML=`<div class="st-row">${button("‹　返回实训","home()")}
      <small>${l.track} / ${stamp(r.class_id)} · ${r.mine?"本人":"学员 "+esc(r.alias)}</small></div>
      <header class="st-hero"><div><h2>${esc(r.title)}</h2><p>${esc(l.goal)}</p></div>
      <div id="st-count"></div></header>
      <div id="st-alerts" role="status"></div>
      <div class="st-split"><section class="card"><h3>步骤状态</h3><div id="st-steps"></div>
      <p>自查只记录提交进度，视觉和传感器线索不自动计分。</p></section>
      <div><section class="card" id="st-step"></section>
      ${!r.mine && ["active","submitted"].includes(r.status) ? `<section class="card"><h3>教师复核</h3>
      <p>请核对现场表现或教学材料。退回会同时重置依赖当前步骤的后续答案。</p>
      <textarea id="st-note" maxlength="300" placeholder="填写指导意见或通过依据"></textarea>
      <div class="st-nav">${button("发送指导","act('guide')")}
      ${active?"":button("退回所选步骤","act('redo')","btn-danger")+button("通过本次实训","act('pass')","btn-success")}</div></section>`:""}
      ${active && r.mine && l.steps.some(s=>s.signal!=="manual") ? visionPanel() : ""}
      ${active ? `<details class="card"><summary>设备模拟 · 不计分</summary><p>只验证设备消息通路。请勿将模拟结果当作实测值。</p>
      <div class="st-nav">${button("雷达移动","simulate('radar')")+button("红外在场","simulate('infrared')")}</div></details>` : ""}
      </div></div>
      <section class="card"><div class="st-row"><h3>过程与依据</h3><small>最近事件在前</small></div>
      <div id="st-history"></div></section>
      ${active && r.mine ? button("提前结束实训","act('end')","btn-danger") : ""}`;
    choose(selected);
  }
  function choose(i) {
    selected=i;
    const l=run.lesson,s=l.steps[i], answers=run.answers[s.code];
    const can=run.mine && run.status==="active" && !answers;
    $("st-step").innerHTML=`<small>${esc(s.code)} / ${esc(s.tag)} · ${signals[s.signal]}</small>
      <h3>${esc(s.title)}</h3><p>参考 ${s.seconds} 秒 · 宽限 ${l.tolerance} 秒 · 前置 ${s.requires.join("、")||"无"}</p>
      ${s.nodes.map((n,j)=>`<label class="st-node">${can && l.track!==tracks[2]?'<input class="st-value" type="checkbox">':""}
        ${esc(n)}${can && l.track===tracks[2]?'<textarea class="st-value" maxlength="300" placeholder="仅填虚构案例"></textarea>':""}
        ${can?"":"　"+esc(answers?.[j]||"未提交")}</label>`).join("")}
      <div id="st-hints"></div>${can?button("提交当前自查","act('step')","btn-primary"):""}`;
    status();
  }
  function status() {
    const r=run, l=r.lesson;
    const todo=l.steps.find(s=>!r.answers[s.code]);
    $("st-count").innerHTML=`<b>${names[r.status]} · 自查 ${r.count}/${r.total}</b>
      <progress max="${r.total}" value="${r.count}"></progress>
      ${r.status==="active" && todo ? `<small>${esc(todo.code)} 已用 ${Math.max(0,r.server_time-r.since)} 秒${r.analyzing_file?" · 文件分析期间暂停计时":""}</small>`:""}`;
    const guide=[...r.history].reverse().find(h=>h.kind==="教师指导");
    $("st-alerts").innerHTML=warnings(r)+(guide?`<div class="st-tip">教师指导 · ${esc(guide.code)}　${esc(guide.note)}</div>`:"");
    $("st-steps").innerHTML=l.steps.map((s,i)=>{
      const hints=r.history.filter(h=>!h.judgment && h.codes?.includes(s.code)).length;
      return `<button class="st-line ${selected===i?"st-current":""}" onclick="Studio.choose(${i})">
        <span>${esc(s.code)}　${esc(s.title)}${hints?"<br><small>"+hints+" 条候选待核验</small>":""}</span>
        <small>${r.answers[s.code]?"已自查":s===todo&&r.status==="active"?"当前":"未提交"}</small></button>`;
    }).join("");
    const events=[...r.history].reverse();
    const hint=events.find(h=>!h.judgment && h.codes?.includes(l.steps[selected].code));
    $("st-hints").innerHTML=hint?`<p class="st-tip">${esc(hint.note)}。需人工核对。</p>`:"";
    const judge=(h,i)=>{
      const j=h.judgment;
      const result=j?`<b>教师${esc(j.result)} · ${esc(j.code)}　${esc(j.note)}</b>`:"";
      if(!h.evidence || r.mine || !["active","submitted"].includes(r.status)) return result;
      return result+`<div class="st-nav"><select aria-label="核验步骤" id="st-code-${i}">${h.codes.map(c=>`<option ${j?.code===c?"selected":""}>${c}</option>`).join("")}</select>
        ${button("符合","act('accept',"+i+")","btn-sm btn-success")+button("排除","act('reject',"+i+")","btn-sm btn-danger")}</div>`;
    };
    $("st-history").innerHTML=events.map((h,k)=>`<div class="st-event"><small>${time(h.at)}</small>
      <b>${esc(h.kind)}　${esc(h.code)}</b><div>${esc(h.note)}
      ${h.evidence?`<p>${h.evidence.start}–${h.evidence.end} 秒 · ${Number.isFinite(h.evidence.trigger)?"提醒于 "+h.evidence.trigger+" 秒 · ":""}${esc(h.evidence.detail)}</p>`:""}${checks(h.evidence)}${bedSummary(h.bed_tracking)}${fusionSummary(h.fusion)}${judge(h,events.length-1-k)}
      ${h.values?`<p>${h.values.map(esc).join(" / ")}</p>`:""}</div></div>`).join("");
  }
  async function act(action,event=-1) {
    if(action==="end" && !confirm("提前结束将记录未提交项，无法继续本次练习。确定结束？")) return;
    const id=epoch;
    const data={action, event, revision:run.revision, code:event>=0?$("st-code-"+event).value:run.lesson.steps[selected].code,
      note:event>=0?(prompt("请说明复核依据，例如遮挡、仅俯身、体位未变化")||""):($("st-note")?.value||""), values:action==="step"?Array.from(document.querySelectorAll(".st-value"),e=>e.type==="checkbox"?(e.checked?"已核对":""):e.value):[]};
    if(event>=0 && !data.note) return;
    try {
      const fresh=await api("/runs/"+run.id,data);
      if(id!==epoch) return;
      epoch++;
      loading=false;
      if(action==="step" && fresh.count===run.count) { run=fresh; status(); }
      else if(fresh.status===run.status && action==="step") {
        run=fresh; choose(run.lesson.steps.findIndex(s=>!run.answers[s.code]));
      } else if(event>=0) { run=fresh; status(); } else show(fresh);
    } catch(e) { if(id===epoch) { alert(e.message); refresh(); } }
  }
  async function simulate(source) {
    try {
      await api("/runs/"+run.id+"/observations",{event_id:"e"+Date.now(), source, simulated:true,
        observed_at:run.server_time, signal:source==="radar"?"motion":"presence", confidence:.82});
      refresh();
    } catch(e) { fail(e); }
  }
  const moduleNames={zoom:"YOLO11s 手边物品放大检测",region:"CLIP 手口局部比对",pose:"YOLO 多人姿态",bytetrack:"ByteTrack 身份跟踪",objects:"餐具检测",hands:"MediaPipe 手部",bed:"床旁动作时序",meal:"手口动作时序"};
  function bedSummary(b) {
    if (!b || !b.partial) return "";
    return `<div class="st-interaction">部分遮挡时保留轨迹 ${Number(b.partial)} 帧，
      其中跨过 0.72 秒以上缺口后恢复 ${Number(b.resumed||0)} 次。遮挡帧不计入双人定位，不作为动作证据。</div>`;
  }
  function fusionSummary(f) {
    if (!f) return "";
    const c=f.counts||{};
    const objects=Object.entries(f.objects||{}).map(([k,n])=>esc(k)+" "+Number(n)+" 帧");
    const lines=[];
    if(c.pose_runs) lines.push("多人姿态采样 "+c.pose_runs+" 帧，其中至少两条身份轨迹 "+(c.two_tracks||0)+" 帧");
    if(c.hand_runs) lines.push("手部采样 "+c.hand_runs+" 帧，定位到 "+(c.hands||0)+" 只次");
    if(c.object_runs) lines.push("物品采样 "+c.object_runs+" 帧，"+(objects.join("、")||"未检出支持类别"));
    if(f.interactions) {
      const m=f.interactions;
      const items=Object.entries(m.objects).map(([item,n])=>item+" "+n+" 帧");
      lines.push("手边放大 "+(m.counts.zoom||0)+" 帧 · 手口比对 "+(m.counts.region||0)+" 帧");
      if(items.length) lines.push("手边物品　"+items.join("、")+"。计数可能与全画面重复。");
      for(const r of m.observations||[]) lines.push("仅回看　"+r.start+"–"+r.end+" 秒 · "+r.label+
        (r.objects?.length?" · 手边检出 "+r.objects.join("、"):""));
      for(const r of m.replay) lines.push("仅回看　"+r.start+"–"+r.end+" 秒 · "+r.label+"。不关联步骤。");
    }
    const names=keys=>keys.map(k=>esc(moduleNames[k]||k)).join("、");
    return `<details class="st-fusion"><summary>查看协同识别结果 · ${Number(f.total_segments)} 个时序片段${f.interactions?" · "+((f.interactions.observations?.length||0)+f.interactions.replay.length)+" 个补充回看":""}</summary>
      <p>${names(f.modules)}</p>
      ${f.unavailable?.length?`<p>本次停用 ${names(f.unavailable)}</p>`:""}
      ${lines.map(x=>`<p>${esc(x)}</p>`).join("")}
      <p>时序分析仅列出与同类候选重叠的时间段。模型共提出 ${Number(f.raw_segments??f.total_segments)} 段。分值表示模型信号强弱，不能据此评分。</p>
      ${f.segments.map(s=>`<p>${esc(signals[s.kind])}　${Number(s.start)}–${Number(s.end)} 秒 · ST-GCN ${Number(s.graph).toFixed(2)}${s.tcn==null?"":" · MS-TCN "+Number(s.tcn).toFixed(2)}</p>`).join("")}
      ${f.total_segments>f.segments.length?"<p>仅列出前 100 段</p>":""}
    </details>`;
  }
  function checks(e) {
    const r=e?.teaching_review;
    if(!r) return "";
    const m=e.interaction;
    const info=m?`<div class="st-interaction"><b>${esc(m.title)}</b> · 请核验
      ${m.objects.length?`<p>手边检出　${m.objects.map(esc).join("、")}</p>`:""}
      ${e.kind==="mouth"?`<p>同侧手靠近　${m.approach?"已观察":"证据不足"}　撤回　${m.withdrawal?"已观察":"证据不足"}</p>`:""}
      </div>`:"";
    return info+`<details class="st-fusion"><summary>逐项核对 · ${esc(r.version)}</summary>
       <p>${esc(r.status)}</p>${Object.entries(r.checks).map(([label,ok])=>`<p>${esc(label)}　${ok?"已观察":"证据不足"}</p>`).join("")}
       <p>教师核对　${esc(r.manual)}</p></details>`;
  }
  function visionPanel() {
    return `<section class="card"><h3>视觉线索</h3>
      <p class="st-tip">${catalog.research_models?.length ? "学术研究模式 · 已载入床上坐起、翻身、手口轨迹模型。分值反映动作相似性，须结合实际接触和物品核验。" : "当前使用规则复核，翻身请人工核对。"}</p>
      ${catalog.bed_tracker && run.lesson.steps.some(s=>["lift","roll"].includes(s.signal)) ? '<p class="st-tip">床旁辅助定位已开启 · 适用于卧床模拟人。黄线标示模拟人，蓝点标示护理员。部分遮挡时最多保留轨迹 1.4 秒，等待重新定位。提醒时刻与回看区间分别记录。床旁帧与通用双人帧可能重叠。</p>' : ""}
      ${catalog.fusion_modules?.length ? `<details class="st-fusion"><summary>协同识别 · 按课程启用</summary><p>当前可用　${catalog.fusion_modules.map(m=>esc(moduleNames[m]||m)).join("、")}</p>
        <p>青框显示跟踪编号，紫框标出餐具。开启手边物品分析时，先等待手部撤回，再匹配对应步骤。用途不明的动作仅供回看。结束后在“过程与依据”查看时序分析及试用规则。坐起仅采用 ST-GCN 作为时序佐证。</p></details>`:""}
      <p>仅采集已获授权的模拟场景。使用服务器摄像头或 128 MB、10 分钟以内的 MP4。原片临时处理，记录保留候选时间与依据。</p>
      <select id="st-uniform" aria-label="护理员衣服颜色"><option value="dark">护理员穿深色衣服</option><option value="light">护理员穿浅色衣服</option></select>
      <input id="st-file" type="file" accept="video/mp4" aria-label="实训视频">
      <div class="st-nav">${button("分析视频","vision('file')","btn-primary")+button("启动相机","vision('camera')")+button("停止","stop()")}</div>
      <img id="st-preview" alt="识别中的画面" hidden><p id="st-video" role="status">等待采集</p><div id="st-replay"></div></section>`;
  }
  async function vision(mode) {
    const file=$("st-file").files[0];
    if(mode==="file" && !file) { $("st-video").textContent="请先选择 MP4 文件"; return; }
    stop();
    const control=new AbortController();
    stream=control;
    $("st-video").textContent="正在连接视觉引擎…";
    try {
      const response=await fetch("/api/studio/runs/"+run.id+"/vision?mode="+mode+"&uniform="+$("st-uniform").value,{
        method:"POST",headers:{Authorization:"Bearer "+App.state.token,"Content-Type":"video/mp4"},
        body:mode==="file"?file:null,signal:control.signal});
      if(!response.ok) throw Error((await response.json()).detail||"采集失败");
      const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer="";
      while(true) {
        const chunk=await reader.read();
        if(chunk.done || control!==stream) break;
        const lines=(buffer+chunk.value).split("\n"); buffer=lines.pop();
        for(const line of lines) {
          if(!line) continue;
          const part=JSON.parse(line);
          if(part.error) throw Error(part.error);
          if(part.preview) {
            $("st-preview").hidden=false;
            $("st-preview").src="data:image/jpeg;base64,"+part.preview;
          }
          if(part.done && mode==="file") {
            $("st-preview").hidden=true;
            replayFile(file, part.events || [], part.fusion?.interactions?.replay || []);
          }
          const coverage=Object.entries(part.model_windows||{}).map(([k,n])=>signals[k]+(n?" "+n+" 个有效窗口":" 轨迹不足")).join(" / ");
          $("st-video").textContent=part.done ? "采样 "+part.samples+" 帧 · 通用双人 "+part.pairs+" 帧 · "+(part.bed_tracking?"床旁双人 "+part.bed_tracking.paired+" 帧 · 中断后恢复 "+part.bed_tracking.recovered+" 次 · ":"")+(coverage?coverage+"。窗口数不等于动作次数。":"")+"详见过程与依据" :
            part.time+" 秒　"+(part.note||"观察中");
        }
      }
      if(control===stream) refresh();
    } catch(e) { if(control===stream) $("st-video").textContent=e.message; }
    finally { if(control===stream) stream=null; }
  }
  function stepForm(s) {
    return `<fieldset class="st-edit"><legend>步骤</legend>
      <div class="st-grid"><label>编号<input name="code" required value="${esc(s.code)}"></label>
      <label>名称<input name="title" required value="${esc(s.title)}"></label>
      <label>标签<input name="tag" required value="${esc(s.tag)}"></label>
      <label>秒数<input type="number" name="seconds" min="5" max="3600" required value="${s.seconds}"></label>
      <label>前置编号，逗号隔开<input name="requires" value="${esc(s.requires.join(','))}"></label>
      <label>观察方式<select name="signal">${Object.entries(signals).map(([v,label])=>
        `<option value="${v}" ${s.signal===v?"selected":""}>${label}</option>`).join("")}</select></label></div>
      <label>关键节点，每行一项<textarea name="nodes" required>${esc(s.nodes.join("\n"))}</textarea></label>
      <button type="button" class="btn btn-sm btn-danger" onclick="this.closest('fieldset').remove()">移除此步</button></fieldset>`;
  }
  function edit(i) {
    const l=catalog.lessons[i];
    if(!catalog.groups.length) {
      App.openModal('<h3>先创建班级</h3><p>添加学员后即可为该班配置任务。</p><div class="modal-actions"><button class="btn" onclick="App.closeModal()">取消</button><button class="btn btn-primary" onclick="App.closeModal();App.go(\'classes\')">班级管理</button></div>');
      return;
    }
    App.openModal(`<form class="st" id="st-form">
      <h3>${l.track} · 发布新版本</h3><p>原有记录保留当时版本。步骤按列表顺序展示，通过前置编号限定依赖。</p>
      <label>班级<select id="st-class">${catalog.groups.map(g=>`<option value="${esc(g.id)}" ${l.class_id===g.id?"selected":""}>${esc(g.name)}</option>`).join("")}</select></label>
      <label>任务名称<input id="st-title" value="${esc(l.title)}" required></label>
      <label>教学目标<input id="st-goal" value="${esc(l.goal)}" required></label>
      <label>统一宽限秒数<input id="st-time" type="number" min="0" max="300" required value="${l.tolerance}"></label>
      <div id="st-fields">${l.steps.map(stepForm).join("")}</div>
      <button class="btn" type="button" onclick="Studio.addStep()">＋ 添加步骤</button>
      <div class="modal-actions"><button type="button" class="btn" onclick="App.closeModal()">取消</button>
      <button class="btn btn-primary">发布到班级</button></div><p id="st-msg" role="alert"></p></form>`);
    $("st-form").onsubmit=async e=>{
      e.preventDefault();
      const steps=Array.from(document.querySelectorAll(".st-edit"),box=>{
        const step=Object.fromEntries(Array.from(box.querySelectorAll("[name]"),el=>[el.name,el.value.trim()]));
        step.seconds=Number(step.seconds);
        step.requires=step.requires.split(/[,，\s]+/).filter(Boolean);
        step.nodes=step.nodes.split("\n").map(s=>s.trim()).filter(Boolean);
        return step;
      });
      try {
        await api("/lessons",{class_id:$("st-class").value,lesson:{track:l.track,title:$("st-title").value,
          goal:$("st-goal").value,tolerance:Number($("st-time").value),steps}});
        App.closeModal(); home();
      } catch(err) { if($("st-msg")) $("st-msg").textContent=err.message; }
    };
  }
  function addStep() {
    const fields=$("st-fields"), boxes=fields.querySelectorAll(".st-edit");
    const prev=boxes.length ? boxes[boxes.length-1].querySelector("[name=code]").value : "";
    fields.insertAdjacentHTML("beforeend",stepForm({code:"S"+(boxes.length+1),title:"",tag:"核对",seconds:60,
      nodes:[],signal:"manual",requires:prev?[prev]:[]}));
  }
  window.addEventListener("pagehide",stop);
  return {home,dispose,tab,begin,openRun,choose,act,simulate,vision,stop,edit,addStep};
})();
