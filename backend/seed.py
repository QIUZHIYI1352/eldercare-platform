"""初始化种子数据：默认账号、标准护理流程、可识别动作模板"""
from backend import database as db
from backend import auth
import os


def seed():
    # ---- 管理员初始化 ----
    if not db.query_one("SELECT id FROM users WHERE username = 'admin'"):
        initial_password = os.environ.get("ADMIN_INITIAL_PASSWORD", "")
        if len(initial_password) < 12:
            raise RuntimeError(
                "首次启动必须设置 ADMIN_INITIAL_PASSWORD（至少 12 个字符）")
        db.execute(
            "INSERT INTO users (id, username, password_hash, name, role, organization, phone, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (db.gen_id("user"), "admin", auth.hash_password(initial_password),
             "系统管理员", "admin", "智慧养老管理中心", "13800000000", db.now()),
        )
    # 可预测的演示账号仅在显式开启时创建，绝不作为部署默认值。
    if os.environ.get("SEED_DEMO_USERS", "false").strip().lower() in ("1", "true", "yes"):
        sample_users = [
            ("nurse001", "护理大学生", "nursing_student", "某某护理学院", "13900000001"),
            ("caregiver001", "长期护理员", "long_term_caregiver", "社区居家养老中心", "13900000002"),
            ("elderly001", "养老护理员", "elderly_caregiver", "养老服务机构", "13900000003"),
            ("teacher001", "养老服务师", "elderly_service_teacher", "养老服务培训中心", "13900000004"),
        ]
        for uname, name, role, org, phone in sample_users:
            if not db.query_one("SELECT id FROM users WHERE username = ?", (uname,)):
                db.execute(
                    "INSERT INTO users (id, username, password_hash, name, role, organization, phone, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (db.gen_id("user"), uname, auth.hash_password("123456"),
                     name, role, org, phone, db.now()),
                )

    # ---- 动作模板（仅当动作表为空时初始化，避免覆盖用户自定义）----
    if db.query_one("SELECT COUNT(*) AS c FROM actions")["c"] == 0:
        action_defs = [
            # 角度类动作改用 3D 机位无关特征（trunk_vs_leg_angle / l_knee_angle），
            # 根治「远景示范 vs 近景摄像头」的阈值漂移；手部/距离类动作仍用 2D
            # 特征（见 monitor_session 规则判定处对两套特征的合并）。
            # 阈值按示范视频实测保守取值：站立 trunk_vs_leg≈134，前倾≈75，坐姿<40；
            # 下蹲膝角中位 72~76、站立 138~150。
            ("站立准备", "通用", "身体直立，躯干接近垂直",
             [{"joint": "trunk_vs_leg_angle", "op": ">=", "value": 130}], 0.5),
            ("弯腰操作", "通用", "躯干前倾，靠近老人/床面",
             [{"joint": "trunk_vs_leg_angle", "op": "<=", "value": 110}], 0.5),
            ("深弯腰低位操作", "通用", "大幅前倾，进行低位护理操作",
             [{"joint": "trunk_vs_leg_angle", "op": "<=", "value": 70}], 0.5),
            ("屈膝下蹲", "通用", "双膝弯曲下蹲调整重心",
             [{"joint": "l_knee_angle", "op": "<=", "value": 95},
              {"joint": "r_knee_angle", "op": "<=", "value": 95}], 0.5),
            ("双臂抬起", "通用", "双臂抬高过肩，扶持或操作",
             [{"joint": "hand_height_left", "op": "<=", "value": -0.1},
              {"joint": "hand_height_right", "op": "<=", "value": -0.1}], 0.5),
            ("双手靠近", "通用", "双手靠近胸前，进行搓洗/扶持/固定",
             [{"joint": "hands_distance", "op": "<=", "value": 0.55}], 0.5),
        ]
        ids = {}
        for name, cat, desc, conds, dur in action_defs:
            aid = db.gen_id("act")
            ids[name] = aid
            db.execute(
                "INSERT INTO actions (id, name, category, description, conditions, duration, sample_ref, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (aid, name, cat, desc, db.json_dump(conds), dur, "", "system", db.now()),
            )

        # ---- 标准护理流程（步骤 action 引用上面动作）----
        process_defs = [
            ("协助卧床老人翻身", "生活照料",
             "协助长期卧床老人由仰卧翻转为侧卧，防止压疮",
             [("洗手准备（双手搓洗）", "双手靠近"),
              ("弯腰靠近老人", "弯腰操作"),
              ("屈膝调整重心", "屈膝下蹲"),
              ("双臂抬起扶持老人", "双臂抬起"),
              ("双手靠近固定体位", "双手靠近"),
              ("深弯腰整理背部垫枕", "深弯腰低位操作")]),
            ("协助老人进食", "生活照料",
             "协助行动不便老人安全进食",
             [("洗手准备（双手搓洗）", "双手靠近"),
              ("弯腰调整床头角度", "弯腰操作"),
              ("站立观察进食状态", "站立准备"),
              ("双手靠近协助持碗", "双手靠近")]),
            ("口腔护理", "基础护理",
             "为卧床老人进行口腔清洁",
             [("双手靠近准备器械", "双手靠近"),
              ("弯腰靠近老人", "弯腰操作"),
              ("屈膝下蹲操作", "屈膝下蹲"),
              ("双臂抬起进行擦拭", "双臂抬起")]),
            ("床-轮椅转移", "康复护理",
             "协助老人从床安全转移至轮椅",
             [("站立准备", "站立准备"),
              ("弯腰扶持老人", "弯腰操作"),
              ("屈膝下蹲发力", "屈膝下蹲"),
              ("双臂抬起环抱", "双臂抬起"),
              ("双手靠近固定", "双手靠近")]),
        ]
        for pname, cat, desc, steps in process_defs:
            pid = db.gen_id("proc")
            step_list = []
            for order, (sname, aname) in enumerate(steps, 1):
                step_list.append({"order": order, "name": sname, "action_id": ids[aname]})
            db.execute(
                "INSERT INTO processes (id, name, category, description, steps, created_by, created_at) VALUES (?,?,?,?,?,?,?)",
                (pid, pname, cat, desc, db.json_dump(step_list), "system", db.now()),
            )

    # ---- 进食护理专用动作「抬臂到面部」（幂等，按名查重）----
    # 现有「双臂抬起」要求双手过肩（hand_height <= -0.1），而进食护理的
    # 「擦拭口角」只需手抬到面部/嘴的高度。嘴在肩**上方**，因此「手到面部」
    # 的 hand_height 应是 <= 0（手腕不低于肩），实测示范视频里擦嘴时刻
    # hand_height 为负值（约 -2~-6，远景尺度）。
    # 早先写成 <= 0.5 是失准阈值：它把「手在肩下方半倍肩宽内」也当成抬臂，
    # 会把近景下「双手在胸前搓洗/抱臂」误判成擦拭口角（手在胸前时 hand_height
    # 恰好落在 0~0.5）。故收紧到 0.0，只认「手不低于肩」。用「双臂抬起」会漏报
    # 真实擦拭动作——护理员擦嘴角时手只到嘴的高度、不过肩。故为进食场景单独
    # 建「抬臂到面部」，不动共享的「双臂抬起」（它仍被口腔护理/翻身/转移等
    # 需要过肩的场景使用）。
    _wipe_name = "抬臂到面部（擦拭口角）"
    _wipe = db.query_one("SELECT id FROM actions WHERE name = ?", (_wipe_name,))
    if _wipe:
        _wipe_id = _wipe["id"]
    else:
        _wipe_id = db.gen_id("act")
        db.execute(
            "INSERT INTO actions (id, name, category, description, conditions, duration, sample_ref, template_type, template_data, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (_wipe_id, _wipe_name, "通用",
             "双手抬到面部高度进行擦拭口角/喂食，不必过肩（区别于双臂抬起过肩）",
             db.json_dump([
                 {"joint": "hand_height_left", "op": "<=", "value": 0.0},
                 {"joint": "hand_height_right", "op": "<=", "value": 0.0},
             ]), 0.5, "", "rule", db.json_dump({}), "system", db.now()),
        )

    # ---- 协助老年人进食护理操作（幂等录入，按名查重）----
    # 底稿在 docs/协助老年人进食护理操作-标准步骤库.md。步骤只保留姿态可识别的
    # 动作（洗手 / 协助坐直前倾 / 屈膝喂食 / 抬臂擦拭口角）；认知/精细手部环节
    # 姿态引擎看不见，留在文档做人工评分参考，不硬塞进比对（否则被误判「遗漏」）。
    _feeding_name = "协助老年人进食护理操作"
    _feeding = db.query_one(
        "SELECT id, steps FROM processes WHERE name = ?", (_feeding_name,))
    if _feeding is None:
        # 全新库：新建，第 4 步绑「抬臂到面部」
        _act = {}
        for _aname in ("双手靠近", "弯腰操作", "屈膝下蹲", _wipe_name):
            _row = db.query_one("SELECT id FROM actions WHERE name = ?", (_aname,))
            if _row:
                _act[_aname] = _row["id"]
        _steps = []
        _order = 0
        for _sname, _aname in [
            ("洗手准备（双手搓洗）", "双手靠近"),
            ("协助老人坐直前倾", "弯腰操作"),
            ("屈膝下蹲喂食（视线平齐）", "屈膝下蹲"),
            ("抬臂擦拭口角", _wipe_name),
        ]:
            if _aname not in _act:
                continue
            _order += 1
            _steps.append({"order": _order, "name": _sname,
                           "action_id": _act[_aname]})
        if _steps:
            db.execute(
                "INSERT INTO processes (id, name, category, description, steps, created_by, created_at) VALUES (?,?,?,?,?,?,?)",
                (db.gen_id("proc"), _feeding_name, "生活照料",
                 "协助老年人进食的规范操作：进食前准备→协助进食→进食后整理。"
                 "机器比对仅覆盖姿态可识别的动作，完整文字规范见标准步骤库文档。",
                 db.json_dump(_steps), "system", db.now()),
            )
    else:
        # 旧库已存在：把第 4 步从「双臂抬起」迁移到「抬臂到面部」
        _steps = db.json_load(_feeding["steps"])
        _old = db.query_one("SELECT id FROM actions WHERE name = ?", ("双臂抬起",))
        _old_id = _old["id"] if _old else None
        _changed = False
        for _s in _steps:
            if _s.get("order") == 4 and _old_id and _s.get("action_id") == _old_id:
                _s["action_id"] = _wipe_id
                _changed = True
        if _changed:
            db.execute("UPDATE processes SET steps = ? WHERE id = ?",
                       (db.json_dump(_steps), _feeding["id"]))

    # ---- 补历史动作的 template_type（seed 早期漏写，不影响判定但数据应规范）----
    db.execute(
        "UPDATE actions SET template_type = 'rule' "
        "WHERE template_type IS NULL OR template_type = ''")

    # ---- 扶起老人（协助坐起）：状态机动作（幂等录入，按名查重）----
    # 判定标准草案见 docs/协助转移与扶起操作-判定标准.md。与 rule/sequence 不同，
    # 状态机把「操作要领」落成有序状态，最后一个状态（坐起保持）达成才判完成；
    # 中间状态引用「老人侧」特征（elder_trunk_lean），老人没被抬起来就到不了
    # 最后状态——单人弯腰的误报从结构上被排除。需护理员+老人双人同框。
    _lift_name = "扶起老人（协助坐起）"
    _lift = db.query_one("SELECT id FROM actions WHERE name = ?", (_lift_name,))
    if _lift is None:
        _lift_id = db.gen_id("act")
        _lift_states = [
            {"name": "弯腰靠近", "conditions": [
                {"joint": "trunk_vs_leg_angle", "op": "<=", "value": 110},
                {"joint": "hand_to_torso", "op": "<=", "value": 1.2}],
             "min_hold": 0.4},
            {"name": "双手接触扶持", "conditions": [
                {"joint": "hand_to_torso", "op": "<=", "value": 0.6},
                {"joint": "elder_present", "op": "==", "value": 1}],
             "min_hold": 0.5},
            {"name": "发力抬起", "conditions": [
                {"joint": "elder_trunk_lean", "op": "<=", "value": 45},
                {"joint": "elder_present", "op": "==", "value": 1}],
             "min_hold": 0.5},
            {"name": "坐起保持", "conditions": [
                {"joint": "elder_trunk_lean", "op": "<=", "value": 45},
                {"joint": "hand_to_torso", "op": "<=", "value": 0.8}],
             "min_hold": 1.0},
        ]
        db.execute(
            "INSERT INTO actions (id, name, category, description, conditions, duration, sample_ref, template_type, template_data, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (_lift_id, _lift_name, "生活照料",
             "协助卧床/坐位老人坐起：弯腰靠近 → 双手接触扶持 → 发力抬起 → 坐起保持。"
             "状态机判定（需护理员+老人双人同框），老人被抬起（躯干接近直立）是完成的关键证据。",
             db.json_dump([]), 0.0, "", "state_machine",
             db.json_dump({"states": _lift_states}), "system", db.now()),
        )

    # ---- 示例设备 ----
    if db.query_one("SELECT COUNT(*) AS c FROM devices")["c"] == 0:
        db.execute(
            "INSERT INTO devices (id, name, type, url, location, status, privacy_mask, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (db.gen_id("dev"), "1号护理床摄像头", "USB摄像头", "0", "A栋101护理间", "offline", 1, db.now()),
        )

    print("种子数据初始化完成")
    print("用户种子数据初始化完成")
