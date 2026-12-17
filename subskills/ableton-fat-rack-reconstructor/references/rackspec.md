# RackSpec 最小规范（RackSpec Minimal Contract）

把原件记录在 `source`、`root`、`controls` 和 `external_dependencies`。每条未知项可被多个假设引用。把本机选型、实现与验证记录在 `implementation` 和 `validation`。读旧记录时，缺少实现或验证字段表示该项尚无记录。

## 字段与证据

| 状态 | 含义 |
|---|---|
| `observed` | 在指定的原件截图、文件、音频或现场直接观察到该属性 |
| `inferred` | 已有证据支持的间接推断，保留依据 |
| `assumed_default` | 实现中采用目标环境的默认值，原件取值仍待证实 |
| `unknown` | 当前材料无法确定，用 `null` 表示未知值 |
| `unsupported` | 当前后端无法读取或写入该项 |
| `missing` | 已确认所需依赖在目标环境不可用，记录原因 |
| `verified_runtime` | 在指明的 Live 实例和资产上实际加载并回读过该属性 |

源节点用稳定 ID 表达递归的 Rack、Chain、设备和父子关系。同一 Chain 的设备按串联顺序排列，多个 Chain 的实际输出还取决于开关、区间、淡变、音量与路由。通过控制边关联 Macro 与目标参数，通过外部路由记录侧链和返回轨。定位未知字段时保留 `node_id` 或控制 ID，以及具体属性。区分“看见设备，但本机缺少它”和“原件里这个位置是什么都看不清”。

## 三层贯通示例

以下是教学用的假想案例。截图里有一个 Delay 和一个名为 Tail 的 Macro，参考录音中转动 Tail 后可辨认的回声变多。两种解释能产生相似听感，却需要不同的映射。示例中的库存结果也是假设条件。

```yaml
schema_version: 0.3.0
mode: reconstruction
source:
  evidence:
    - {id: img_01, type: screenshot, location: "示例画面的 Macro 栏与 Echo 链"}
    - {id: audio_01, type: reference_audio, location: "示例录音 0–4 秒，单击声后留白"}
root:
  id: rack_01
  kind: rack
  chains:
    - id: chain_echo
      kind: chain
      name: Echo
      devices:
        - id: delay_01
          kind: device
          identity:
            product: {value: Example Tape Delay, status: observed, evidence_id: img_01}
            format: {value: null, status: unknown}
controls:
  macros:
    - id: macro_tail
      name: {value: Tail, status: observed, evidence_id: img_01}
      mappings: {value: null, status: unknown}
provenance:
  unresolved_questions:
    - {id: Q1, target: macro_tail.mappings, question: "Tail 怎样让更多回声变得可听？"}
  hypotheses:
    - id: H1
      kind: creative_hypothesis
      question_id: Q1
      evidence_ids: [img_01, audio_01]
      mechanism: "Tail 提高延迟反馈量"
      rationale: "衰减变慢能解释可辨回声变多，线索尚不足以读出映射"
      confidence: medium
      prediction: "同一脉冲下，后一次与前一次回声的幅度比随 Tail 增大"
      test: "用同一脉冲分别录低、高 Tail，留出完整尾音，比较相邻回声的幅度比"
      next: "比值升高优先试反馈映射；比值稳定则检查 H2"
    - id: H2
      kind: creative_hypothesis
      question_id: Q1
      evidence_ids: [img_01, audio_01]
      mechanism: "反馈固定，Tail 提高纯湿声支路音量"
      rationale: "原先低于听觉阈值的回声也会浮现；需有独立湿声增益"
      confidence: low
      prediction: "各次回声近似同比变响，相邻回声的幅度比基本稳定"
      test: "沿用 H1 的两次录音，同时对比第一声回声与干脉冲的幅度比"
      next: "湿声整体抬升时优先试支路音量映射；若两种比值都变，检查联动映射"
implementation:
  selected_hypothesis_ids: [H1]
  alternatives: [H2]
  selection_reason: "画面已见 Delay，反馈映射可以先用单设备检验"
  substitutions:
    - source_node_id: delay_01
      original_availability: {status: missing, reason: "示例条件：目标 Live 无此产品"}
      candidate: {product: Delay, format: native, load_test: pending}
      role: "产生等间隔回声并控制尾音衰减"
      remap: "H1 把 Tail 映射至 Feedback，限制上限；H2 改映射到纯湿支路音量"
      compromise: "原插件的磁带染色与调制深度仍待比较"
      audition: "先试载再用同一脉冲测回声间隔和衰减，比较时匹配输出响度"
compile:
  backend: null
  degradations: []
validation:
  live_load: pending
  readback_match: pending
  audio_comparison: pending
```

## 从方案到交付

按 `question_id` 将机制不同的候选编组，按证据和影响排序。新证据到来后保留淘汰原因；若测试用的是仿作，只记录哪个版本更接近参考。原插件标识和映射保留在原件层，本机替代另记原节点、实际格式与试载结果。库存未查到、确认缺失、候选待试载和已经加载是四种不同结果。

交付时给出所选候选、实际 Set/轨道或预设位置、原件与实装差异，以及加载、结构回读和试听的各自结果。只在实际读回对应属性后标记 `verified_runtime`。原件中的隐藏映射仍由原件证据决定。
