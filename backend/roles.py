"""角色定义与权限集合的**唯一来源**。

## 为什么要有这个模块

复审发现同一组角色集合曾在本仓库被定义了四次、值完全相同、但分头维护：

    backend/routers/tasks.py:10        TEACHER_ROLES = {"admin", "elderly_service_teacher"}
    backend/routers/assessment.py:15   TEACHER_ROLES = {"admin", "elderly_service_teacher"}
    backend/routers/monitoring.py:87   _VIEW_ALL_ROLES = {"admin", "elderly_service_teacher"}
    backend/routers/training.py:13     user["role"] in ("admin", "elderly_service_teacher")

改一处漏三处不会报错，只会让权限出现**静默的不一致**——这类问题与
`unknown_joints` / `missing_keys` 要防的静默失效是同一类，故按同一标准处理。

现在只允许在这里定义；`tests/test_architecture.py` 有一条约束扫描
`backend/**`，出现「含 ≥2 个角色字面量的 set/list/tuple」即失败。

## 与 config.ROLES 的关系

`config.ROLES` 是「角色 -> 中文名」的展示用映射（含全部 5 个角色）。
本模块是「角色 -> 权限分组」的授权用集合。两者必须一致，
由 `test_roles_cover_config_roles` 钉住——避免以后加角色时只改了一边。
"""

ADMIN = "admin"
NURSING_STUDENT = "nursing_student"
LONG_TERM_CAREGIVER = "long_term_caregiver"
ELDERLY_CAREGIVER = "elderly_caregiver"
ELDERLY_SERVICE_TEACHER = "elderly_service_teacher"

# 可维护培训标准（流程/动作/设备）、可管理班级与任务的角色
TEACHER_ROLES = frozenset({ADMIN, ELDERLY_SERVICE_TEACHER})

# 可被编入班级、可执行任务的学员角色
STUDENT_ROLES = frozenset({NURSING_STUDENT, LONG_TERM_CAREGIVER, ELDERLY_CAREGIVER})

# 可跨用户查看监控会话（教学看板）。语义化别名，避免再写出第四份同值集合。
VIEW_ALL_SESSIONS_ROLES = TEACHER_ROLES
