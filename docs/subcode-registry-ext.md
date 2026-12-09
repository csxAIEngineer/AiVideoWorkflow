<!-- EXT-SUBCODE-Registry:START（唯一计数口径 · 由 gen_subcode_registry.py 生成）-->
共 7 个扩展子码。
- EXT-HOOK-01 | script | 前10秒钩子缺失：首场>10s 或缺 钩子： 字段或类型不在库
- EXT-PACK-01 | feed | G1 时长窗越界：单元Σ不在 [max(路线unit_min,4), 路线unit_max]；单镜自身超上限则转 owner=storyboard
- EXT-PACK-02 | feed | G2 覆盖与顺序：漏镜/重镜/乱序/越界（顺序错会让时码全乱，故必须整表判红不局部修）
- EXT-PACK-03 | feed | G3 接续手段：切点未声明①②③④，或在不该用首帧接续处用①（与 caps.continuity/互斥位不相容）
- EXT-PACK-04 | feed | G4 对白跨单元：一刀把整句台词截成两段
- EXT-PACK-05 | feed | 划分结构错：单元号重复/区间断裂/在切点行写秒数（模型输出契约违规，走 L2 返修）
- EXT-PACK-06 | feed | 路线事实读不到：拒绝裁决并 escalate，绝不用写死常数硬切（那是 P0 前的老行为）
<!-- EXT-SUBCODE-Registry:END -->
