<!-- EXT-SUBCODE-Registry:START（唯一计数口径 · 由 gen_subcode_registry.py 生成）-->
共 13 个扩展子码。
- EXT-HOOK-01 | script | 前10秒钩子缺失：首场>10s 或缺 钩子： 字段或类型不在库
- EXT-HOOK-02 | script | 结构标记被当成说话人：钩子写进了对白栏/台词栏（speaker=钩子），渲染层会拼出「钩子在画内开口…」，一句场景描述被当台词念成旁白
- EXT-PACK-01 | feed | G1 时长窗越界：单元Σ不在 [max(路线unit_min,4), 路线unit_max]；单镜自身超上限则转 owner=storyboard
- EXT-PACK-02 | feed | G2 覆盖与顺序：漏镜/重镜/乱序/越界（顺序错会让时码全乱，故必须整表判红不局部修）
- EXT-PACK-03 | feed | G3 接续手段：切点未声明①②③④，或在不该用首帧接续处用①（与 caps.continuity/互斥位不相容）
- EXT-PACK-04 | feed | G4 对白跨单元：一刀把整句台词截成两段
- EXT-PACK-05 | feed | 划分结构错：单元号重复/区间断裂/在切点行写秒数（模型输出契约违规，走 L2 返修）
- EXT-PACK-06 | feed | 路线事实读不到：拒绝裁决并 escalate，绝不用写死常数硬切（那是 P0 前的老行为）
- EXT-WAIT-01 | render | 出片超总时限·厂商还在排队（PENDING/queued）：停牌并留任务号与 poll_url，不重发（时限=路线包 runtime.render_max_wait_s）
- EXT-WAIT-02 | render | 出片超总时限·厂商说在渲染但远慢于实测（happywan-prime @480P 实测 45 秒=260 秒/5 秒=92 秒）：停牌留任务号，提示查厂商侧拥塞，不重发
- EXT-WAIT-03 | render | 出片超总时限·查询拿不到可判断的状态（空/未知，或查询次数触顶）：停牌留任务号与 poll_url，指向查询链路而不是片子本身
- EXT-WAIT-04 | render | 查询被厂商限流（429 / Throttling 族）：退避计入总时限、不烧重试额度、不判失败；文案必须说清是厂商在挡请求，不是内容问题
- EXT-WAIT-05 | render | 本机那几步（拼接/声轨/字幕）超总时限：这一步没有任务号也不再计费，停牌后重跑本机这一步即可
<!-- EXT-SUBCODE-Registry:END -->
