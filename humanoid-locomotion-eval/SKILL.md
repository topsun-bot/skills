---
name: humanoid-locomotion-eval
description: >-
  Use for pre-training alignment (开训前对齐), policy evaluation, ONNX/Sim2Sim
  verification, or Sim2Real deployment checks on humanoid robot locomotion and
  whole-body control (G1, R1, RPO/萝卜头), across three tracks: (1) blind
  proprioceptive locomotion (盲走), (2) camera/LiDAR perceptive locomotion
  (感知运控), or (3) SuperMimic dance / expressive motion tracking including
  backflip & get-up recovery (跳舞/SuperMimic/后空翻/倒地起身). Automatically
  selects the matching track checklist.
---

# 人形机器人运控验收技能（三轨自动匹配 · 仿真/上机分档）

## 执行节奏（前对齐 · 中不扰 · 后严验）

1. **训练前（快速对齐，不跑评测）**：开训或新建实验前，读取对应专项文档的 `## 零、训练前快速对齐`，只核对配置无硬伤（机型/关节序、无特权真值泄漏、核心随机化与防 reward hacking 约束）即可开跑，避免白训返工。
2. **训练中（不打扰）**：正常盯训练日志、loss/reward/存活率曲线，**不主动跑全套 MuJoCo 验收**；仅在用户明确要求抽验阶段 checkpoint 时执行快速核查。
3. **训练后（严格闭环验收）**：默认执行 **【仿真阶段必过（Sim Gate）】**；准备上真机部署或用户要求全量压测时，追加执行 **【上真机前加测（Sim2Real Gate）】**。未达标项直接用于指导下一轮调参。

## 第一步：按任务类型自动匹配并读取专项文档

**必须先用 `read_file` 读取对应专项文档**再执行：
1. **盲走运控（纯本体感知）** → [blind-locomotion.md](./references/blind-locomotion.md)
2. **感知运控（相机 / 激光雷达 / 高程图）** → [perceptive-locomotion.md](./references/perceptive-locomotion.md)
3. **跳舞专用 SuperMimic（常规舞蹈 / 后空翻 / 倒地起身）** → [supermimic-dance.md](./references/supermimic-dance.md)

**多轨合并规则**：若单策略跨两轨（如“感知 + 拟人模仿”），同时读取两份文档；通用 Gate 取**最严交集**，专项指标冲突时以主任务安全优先（如地形安全不摔优先于上肢高保真），并在报告中分项列出。

---

## 第二步：三类通用的核心门槛

### A. 仿真阶段必过（Sim Gate）

- **Gate 0（导出与仿真接口对齐 — Fail-Fast 短路）**：
  - 导出部署格式（`ONNX` / `TorchScript`），与 PyTorch 原策略在相同观测下最大绝对误差 `< 1e-4`（推荐 `< 1e-5`）；若策略含 **History Buffer / RNN / LSTM / 状态估计器**，必须额外验证**隐状态初始化/重置与连续多步滚窗递推（`≥ 50` 步）最大误差 `< 1e-4`**（禁止仅验单帧静态输入输出）。
  - 核对 **训练仿真器 ↔ MuJoCo** 完全一致：`joint_names` 关节顺序、`default_joint_pos`、`action_scale`、`Kp`/`Kd`、观测归一化（`obs_rms`）与裁剪、历史帧堆叠顺序、四元数序（`wxyz` vs `xyzw`）与 IMU 坐标系、`last_action` 截断口径，以及 MuJoCo 高频子步（如 500 Hz）显式 PD 与力矩截断。
  - **短路规则**：Gate 0 任一项不通过，**直接判 `FAIL` 并立即中止后续全量评测**，先修导出/接口。

- **Gate S（动力学与物理安全）**：
  - **单关节力矩与转速包络（Per-Joint）**：按电机**峰值力矩**（区分 URDF 持续力矩标法）逐关节统计 `|τ| ≥ 0.95 τ_peak` 占比，稳态及长时连续运动要求**最大单关节饱和率 `< 5%`**（禁止用全身均值掩盖单关节过载）、单次连续打满 `≤ 0.2 s`；短时高爆发特技（后空翻、起身发力段）按专项文档绝对时间窗口覆写，**严禁拉长前后静立时长稀释饱和占比**。高动态任务（30 cm 高台阶、后空翻等）须核查**电机 Torque-Speed 外特性（高速反电动势降额或功率上限）**。
  - **动作平滑与防硬砸地**：无高频震荡/鬼畜抖动，无直膝锁定硬砸地（knee lock-out stomp）或异常足底冲击。
  - **自碰撞与限位**：评测用 MJCF 必须开启关键连杆自碰撞检测（或显式最小距离统计），无明显肢体自碰撞（舞蹈/特技专项执行零自碰撞加严口径）；禁止持续顶死或高频撞击关节硬限位（允许极限动作瞬时轻擦并记录）。

- **Gate V（独立 MuJoCo Sim2Sim、统计协议与视觉闭环）**：
  - **统计有效性**：训练器指标须基于大样本统计（如 `≥ 100 episodes/工况` 或 `≥ 256 并行环境`）；独立 MuJoCo 须用**导出策略**零微调（Zero-shot）跑满各核心场景规定时长/路径（注明 seed 与场景参数，具体通过率按各专项文档执行）。
  - **视觉实看闭环**：渲染多视角视频（至少侧视 + 斜 45°）并生成关键帧拼图；**必须用 `read_file` 亲自查看关键帧图片**后再撰写观感，严禁未看图凭空描述。

### B. 上真机前加测（Sim2Real Gate）
- **真机 SDK 接口与安全护栏**：核对导出策略与目标真机部署 SDK（如 `unitree_sdk2` / RPO 部署 SDK）完全对齐，确认站立起机与策略切入/切出软启动安全。
- **板载实时性**：目标机载算力（或等效 CPU）单步推理耗时 **`p99 < 5 ms`**（@50 Hz 控制周期）。
- **真机失配压测**：在各专项 Sim2Real 项基础上，补测 **PD / 电机强度偏差（`±10%–15%`）**、**关节零偏（`±0.02 rad`）/ IMU 噪声** 与 **`10–20 ms` 本体控制延迟**。
- **跨策略热切换（Skill Transition，多策略联动时必测）**：在独立 MuJoCo 跑通连续切换链路（如 `摔倒→起身→盲走`、`行走↔舞蹈/后空翻`、`盲走↔感知`），核查 PD/`default_pos` 平滑过渡、历史缓冲/隐状态清理，切换瞬间无力矩尖峰或二次失衡。

---

## 第三步：判定分级标准（PASS / CONDITIONAL / FAIL）

各专项指标采用 **目标值 / 硬上限** 双阈值（未标双阈值时为硬上限），**按当前选定档位（Sim 或 Sim2Real）独立评级**：
- **`PASS`**：当前选定档位（`Sim` 或 `Sim2Real`）下，Gate 0 / Gate S / Gate V 及所有硬红线全部通过且无明显视觉瑕疵（若本次仅跑 `Sim` 档，报告中须注明“仅完成仿真档验收，上真机前须补过 Sim2Real Gate”）。
- **`CONDITIONAL`**：当前档位下 Gate 0、核心零摔倒与物理安全全部通过，但存在非致命受限项（例如：软指标落在目标值与硬上限之间、特定机型如 `R1`/`RPO` 在 `25–30 cm` 高台阶或后空翻触及硬件物理边界、或 `Sim2Real` 档位中部分压测受限）——**必须明确写出适用边界与限制条件**。
- **`FAIL`**：当前档位任一硬红线不通过——Gate 0 失配、独立 MuJoCo 核心场景摔倒、明显 reward hacking 或真值作弊、单关节力矩超窗口持续打满、严重自碰撞或关键指标超硬上限。

---

## 第四步：标准验收报告格式

每次验收按以下固定结构交付（严禁私自放宽阈值、降难度或跳过失败用例）：
1. **元信息与总结论**：结论（`PASS` / `CONDITIONAL` / `FAIL`）、任务类型、档位（`Sim` / `Sim2Real`）、机器人型号与 DoF、模型路径。
2. **通用 Gate 状态表**：逐行报告 `Gate 0`（含单帧/多步递推误差）、`Gate S`（含最大单关节饱和率/时窗与对应关节名、自碰撞状态）、`Gate V`（含样本量/seed）及（若适用）`Sim2Real Gate`。
3. **专项定量对比表**：按对应专项文档输出可解释物理指标（尽量附旧版或 `G1 29-DoF` 对照基准）。
4. **可视化证据与实看观感**：列出视频路径、关键帧拼图（经 `read_file` 实看），客观指出优点与瑕疵。
5. **未达标项与下轮改进建议**：如实标红所有未达标/警告项并分析根因。
