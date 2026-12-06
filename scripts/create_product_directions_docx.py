# -*- coding: utf-8 -*-
"""生成《移动端视频生成/短剧产品方向建议》Word 文档。"""
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn

EAST_ASIA_FONT = "微软雅黑"
LATIN_FONT = "Calibri"
ACCENT = RGBColor(0x1F, 0x4E, 0x79)


def set_style_font(style, size=None, bold=None, color=None):
    font = style.font
    font.name = LATIN_FONT
    if size is not None:
        font.size = Pt(size)
    if bold is not None:
        font.bold = bold
    if color is not None:
        font.color.rgb = color
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), EAST_ASIA_FONT)


def add_para(doc, text, style=None, bold_prefix=None):
    p = doc.add_paragraph(style=style)
    if bold_prefix:
        r = p.add_run(bold_prefix)
        r.bold = True
        p.add_run(text)
    else:
        p.add_run(text)
    return p


def add_bullet(doc, text, bold_prefix=None):
    return add_para(doc, text, style="List Bullet", bold_prefix=bold_prefix)


doc = Document()

# 页面边距
for section in doc.sections:
    section.top_margin = Cm(2.4)
    section.bottom_margin = Cm(2.4)
    section.left_margin = Cm(2.6)
    section.right_margin = Cm(2.6)

# 样式
set_style_font(doc.styles["Normal"], size=11)
doc.styles["Normal"].paragraph_format.space_after = Pt(6)
doc.styles["Normal"].paragraph_format.line_spacing = 1.3
set_style_font(doc.styles["Title"], size=24, bold=True, color=ACCENT)
set_style_font(doc.styles["Heading 1"], size=16, bold=True, color=ACCENT)
set_style_font(doc.styles["Heading 2"], size=13, bold=True, color=ACCENT)
set_style_font(doc.styles["Heading 3"], size=11.5, bold=True)
set_style_font(doc.styles["List Bullet"], size=11)

# ===== 封面标题 =====
doc.add_heading("移动端视频生成 / 短剧产品方向建议", level=0)
p = doc.add_paragraph()
r = p.add_run("基于 2025–2026 年行业数据与 AiVideo 项目现状的产品方向梳理")
r.font.size = Pt(11)
r.font.color.rgb = RGBColor(0x60, 0x60, 0x60)
p = doc.add_paragraph()
r = p.add_run("整理日期：2026 年 12 月 1 日")
r.font.size = Pt(10)
r.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

# ===== 摘要 =====
doc.add_heading("摘要", level=1)
add_para(
    doc,
    "短剧行业已从“流量扩张”进入“内容效率与利润分配重新洗牌”阶段：供给严重过剩、平台分账急剧缩水、"
    "C 端观看入口被巨头锁死，但工具链断点、内容形态差异化和出海服务缺口上仍存在明确机会。"
    "本文梳理六个移动端产品方向，逐一给出市场痛点、成立理由、变现方式与风险，并结合 AiVideo 现有"
    "“聊天立项 → 剧本/资产/分镜 → 参考图一致性 → 出图出片 → 成片”管线给出优先级与组合落地建议。",
)
add_para(
    doc,
    "核心结论：不做“第 N 个短剧观看 App”，也不做“AI 量产代工”；优先做移动创作工具（方向一），"
    "以出海本地化（方向三）与投流素材（方向五）作为同一产品内的增值模块，形成“创作—出海—投放”一条链。",
    bold_prefix="",
)

# ===== 一、市场底色 =====
doc.add_heading("一、市场底色：决定哪些方向是坑", level=1)

add_bullet(
    doc,
    "2026 年前 9 个月上线微短剧约 49 万部（上一年全年仅 3.3 万部），AI 微短剧占比超 95%；"
    "但只有约 1.3% 的作品能过 5000 万播放的盈亏平衡线，约九成承制方亏损。",
    bold_prefix="供给严重过剩、同质化绞杀：",
)
add_bullet(
    doc,
    "红果 AI 短剧万播收益从年初 100–150 元跌到约 5 元，平台取消保底、下线金币任务，"
    "“模板量产赌爆款”模式已经失效；AI 漫剧制作成本可压至每分钟约 500 元（约为真人短剧的 1/10），"
    "进一步加剧供给爆炸。",
    bold_prefix="平台分账急剧缩水：",
)
add_bullet(
    doc,
    "红果日活约 2 亿、人均日使用时长 166 分钟；微信“绿泡泡短剧”2026 年 9 月月活已达 1.56 亿，"
    "并以 90% 现金分成抢供给。正面做通用短剧观看平台几乎没有胜算。",
    bold_prefix="C 端观看入口已被巨头锁死：",
)
add_bullet(
    doc,
    "海外 80–90% 项目无法回本，90% 收入集中在美国市场；头部海外 App 年上新约 300 部，"
    "而市场需求达数千部，供给缺口悬殊；80–90% 依赖国产译制剧，文化适配是硬痛点，"
    "东南亚、拉美、中东渗透率不足一成。",
    bold_prefix="出海有钱赚但高度集中：",
)
add_bullet(
    doc,
    "单镜头能看 ≠ 一百个镜头连得起来。角色一致性、细节穿帮（如人脸伤痕全程保不住）、反复 NG "
    "是最大成本黑洞；行业共识是“内容前置”与题材选择（三幻/神话题材观众包容度高，现实题材细腻度不足）。",
    bold_prefix="AI 制作的真实瓶颈是“连戏”而非“生成”：",
)
add_para(
    doc,
    "机会不在“再做一个播放平台”或“再开一条量产线”，而在：工具链的断点、内容形态的差异化、"
    "以及出海的服务缺口。",
    bold_prefix="结论：",
)

# ===== 二、六大方向 =====
doc.add_heading("二、六大产品方向（含痛点与理由）", level=1)

directions = [
    {
        "title": "方向一：移动端“一人剧组”——聊天式 AI 短剧创作工具",
        "tag": "（最贴合 AiVideo 现有资产）",
        "what": "把 AiVideo 的“聊天立项 → 分阶段写稿 → 机检 → 出片”搬到手机，主打 OPC（单人创作者）和小团队："
                "通勤路上用对话改剧本、审分镜、批生成，云端跑片、手机收通知。核心卖点是“角色/场景资产库 + "
                "跨镜头一致性工作流”，而非泛泛的文生视频。",
        "pains": [
            "现有 AI 短剧工具链（ComfyUI、剧马力等）基本是 PC 工作流，门槛高；行业里大量 OPC 创作者一人包揽"
            "剧本/绘图/配音/剪辑，最需要“随时随地推进项目”。",
            "万播收益暴跌后，创作者唯一出路是降本 + 提质 + 多语言分发，而不是铺量——工具必须帮人“打磨一部”，"
            "而不是“量产十部”。",
        ],
        "why": "AiVideo 管线已解决最难的部分（分阶段写稿、机检、参考图一致性、断点续跑、幂等提交），移动端只是换交互壳；"
               "“跨镜头一致性”正是行业公认的核心痛点，可成为产品主卖点。",
        "money": "订阅 + 算力点数（生成计费）。",
        "risk": "点众剧马力已开放给创作者，巨头工具免费化压力大——必须靠“移动原生 + 一致性工作流”做差异化，不拼模型能力。",
    },
    {
        "title": "方向二：AI 互动短剧 / 分支剧情播放器",
        "tag": "（C 端内容形态差异化）",
        "what": "竖屏短剧消费 App，每集结尾让用户做选择，AI 按选择生成/预生成分支剧情，甚至“输入一句话改变主角命运”。"
                "架构上采用“预生成为主、实时生成为辅”的混合模式。",
        "pains": [
            "内容同质化到极致（逆袭/玄幻/系统流扎堆），用户脱敏；红果下线金币正是因为“羊毛型用户”留存靠刺激而非内容。",
            "付费解锁模式转化有天花板、付费意愿衰减——互动把“为下一集付费”变成“为我的选择付费”，付费动机更强。",
        ],
        "why": "AI 生成让“分支剧情”的成本从“拍 N 版”降到“生成 N 版”，这是传统短剧做不起、只有 AI 时代才成立的形态；"
               "互动内容天然规避与红果的正面库存竞争。",
        "money": "分支解锁 IAP + 订阅 + 广告。",
        "risk": "生成延迟与一致性体验、分支内容审核不可控；需要混合生成架构与完善的内容安全兜底。",
    },
    {
        "title": "方向三：短剧出海本地化工厂",
        "tag": "（B 端服务，移动端做交付台）",
        "what": "面向中小短剧方/发行方的“一键出海”服务：AI 多语种配音 + 口型同步 + 文化适配改写（人名/梗/价值观）+ "
                "多语字幕；手机端做审片、批注、进度与结算。",
        "pains": [
            "海外供给严重依赖译制（国产翻译剧占 80–90%），文化适配差是回本率低的主因之一；新兴市场缺的不是剧，"
            "而是“本地化得像本土剧”的剧。",
            "AI 配音已把译制成本压缩一个数量级，但“配音便宜”不等于“适配到位”，文化改写 + 质检环节仍是人工断点。",
        ],
        "why": "确定性最高的“卖水”生意——不赌爆款，按分钟/按部收服务费；客户是必须出海求生的国内承制方（国内分账已崩）。"
               "AiVideo 的 TTS + 字幕烧录 + 分镜管线可直接复用。",
        "money": "按分钟/按部收取本地化服务费，辅以月度托管套餐。",
        "risk": "交付质量依赖人工质检兜底；先做 1–2 个语种（英语/西语）打样，不要一上来全语种。",
    },
    {
        "title": "方向四：“我当主角”——个人化代入式短剧生成",
        "tag": "（C 端娱乐爆款向）",
        "what": "用户上传几张自拍，选一个爆款模板（逆袭/重生/霸总/古风），AI 把 TA 的脸和声音代入生成一部 1–3 分钟竖屏短剧，"
                "一键分享抖音/朋友圈。",
        "pains": [
            "观众对模板化剧情脱敏，但“爽感”需求没消失——把爽感从“看别人”变成“看自己”是未被满足的增量，"
            "也是同质化红海里少数能靠社交裂变低成本获客的形态。",
            "现有 AI 写真/换脸产品只出静态图或几秒片段，“完整叙事的个人短剧”是空白位。",
        ],
        "why": "AiVideo 的参考图驱动出镜（Ref2VA/首尾帧）正是该产品的技术底座；模板化意味着剧本/分镜可复用，单条生成成本可控。",
        "money": "按条付费 + 会员模板库 + 节日/热点模板营销。",
        "risk": "六个方向里合规成本最高：肖像权与深度合成合规（实名 + 显著标识 + 备案）、生成成本与排队体验；要先过法务再立项。",
    },
    {
        "title": "方向五：短剧投流素材引擎",
        "tag": "（B 端，切行业最大的成本项）",
        "what": "给投流团队/发行方的移动工具：导入成片 → AI 自动切高光钩子（黄金三秒）→ 批量生成多版本竖屏投放素材"
                "（换开头/换字幕/换 BGM/多尺寸）→ A/B 数据回传看板；老板在手机上批素材、看消耗。",
        "pains": [
            "短剧行业成本大头是投流而非制作，“广撒网赌爆款”的失败率本质没变，AI 提高的是试错频率和投放精准度——"
            "素材产能直接决定 ROI。",
            "破亿率跌到 0.48% 的环境下，发行方对“每一分投流钱花得更准”的付费意愿，远强于对“再做一部剧”的付费意愿。",
        ],
        "why": "智能投流素材已被验证是出海高 ROI 投放的核心杠杆，但市面工具多绑定在巨头内部系统；"
               "独立第三方 + 移动端审批流有真实空位。",
        "money": "SaaS 订阅 + 按素材量计费。",
        "risk": "需要对接投放平台数据 API；冷启动要靠 1–2 家发行方共创。",
    },
    {
        "title": "方向六：垂直题材 AI 短剧厂牌 + 社区",
        "tag": "（内容差异化，小而美）",
        "what": "不做全品类平台，只做 AI 最擅长、观众包容度最高的垂直题材——神话/奇幻/科幻（“三幻”）、"
                "山海经/三星堆式东方奇观，或文旅/品牌定制剧；App 兼具观看与创作者社区。",
        "pains": [
            "AI 做现实题材表情动作细腻度不足、容易穿帮，但“大车祸 AI 随便生成，脸上一道伤痕却保不住”——"
            "题材选择本身就是成本结构问题；三幻题材视觉氛围独特、观众对 AI 瑕疵包容度高。",
            "同质化集中在都市逆袭/玄幻系统流，垂直精品反而是稀缺品；国内“短剧 + 文旅/品牌定制”商业模式已成熟，有 B 端买单方。",
        ],
        "why": "避开与红果/绿泡泡拼库存，用“AI 原生奇观内容 + 文旅/品牌 B 端定制收入”养 C 端社区；"
               "AiVideo 支持 21:9 电影画幅，适合做视觉系厂牌。",
        "money": "B 端文旅/品牌定制收入 + C 端会员/打赏。",
        "risk": "C 端增长慢，本质是内容生意而非平台生意，需要持续的内容审美投入，回报周期长。",
    },
]

for d in directions:
    doc.add_heading(d["title"], level=2)
    p = doc.add_paragraph()
    r = p.add_run(d["tag"])
    r.font.color.rgb = RGBColor(0x60, 0x60, 0x60)
    r.font.size = Pt(10)

    doc.add_heading("做什么", level=3)
    add_para(doc, d["what"])
    doc.add_heading("市场痛点", level=3)
    for pain in d["pains"]:
        add_bullet(doc, pain)
    doc.add_heading("为什么成立", level=3)
    add_para(doc, d["why"])
    doc.add_heading("变现与风险", level=3)
    add_para(doc, d["money"], bold_prefix="变现：")
    add_para(doc, d["risk"], bold_prefix="风险：")

# ===== 三、优先级 =====
doc.add_heading("三、优先级建议（结合 AiVideo 现状）", level=1)

rows = [
    ("第一优先", "方向一：移动一人剧组", "复用现有管线 80% 以上，改造成本最低，先活下来"),
    ("第二优先", "方向三：出海本地化", "现金流最确定，不赌爆款，TTS/字幕能力现成"),
    ("第三优先", "方向五：投流素材", "客单价高、痛点硬，但需要 BD 冷启动"),
    ("备选", "方向二 / 方向四", "想象空间大，但分别押注“交互体验”和“合规 + 获客”，适合有余力时做第二曲线"),
    ("谨慎", "方向六：垂直厂牌", "内容生意，回报周期长"),
]

table = doc.add_table(rows=1, cols=3)
table.style = "Light Grid Accent 1"
table.alignment = WD_TABLE_ALIGNMENT.CENTER
hdr = table.rows[0].cells
for i, text in enumerate(["优先级", "方向", "理由"]):
    hdr[i].text = ""
    run = hdr[i].paragraphs[0].add_run(text)
    run.bold = True
for priority, direction, reason in rows:
    cells = table.add_row().cells
    cells[0].text = priority
    cells[1].text = direction
    cells[2].text = reason

# 表格宽度
widths = [Cm(3.2), Cm(5.2), Cm(7.6)]
for row in table.rows:
    for i, w in enumerate(widths):
        row.cells[i].width = w

doc.add_paragraph()

# ===== 四、组合拳 =====
doc.add_heading("四、组合落地建议", level=1)
add_para(
    doc,
    "以方向一为产品主体，把方向三的“多语言一键出海”和方向五的“高光切片投流素材”做成同一 App 里的两个增值模块——"
    "创作、出海、投放一条链，正好覆盖创作者在分账崩塌后“降本、出海、提 ROI”的三个求生动作，"
    "而这三块 AiVideo 代码库都有现成地基。",
)
add_bullet(doc, "第一步：将现有聊天立项/写稿/分镜/出片流程移动化，主打角色资产库与跨镜头一致性，订阅 + 算力点数变现。")
add_bullet(doc, "第二步：上线“一键出海”模块（先英语/西语），按分钟收服务费，验证 B 端现金流。")
add_bullet(doc, "第三步：与 1–2 家发行方共创投流素材模块，打通投放数据回传，形成 SaaS 收入。")
add_bullet(doc, "第二曲线储备：互动短剧（方向二）与个人化代入生成（方向四）在主业稳定后评估立项；方向四立项前先完成肖像权与深度合成合规评估。")

# ===== 五、数据来源 =====
doc.add_heading("五、主要数据来源", level=1)
sources = [
    ("红果收紧保底，腾讯绿泡泡短剧推出 90% 分成（AItop100，2026-11）",
     "https://www.aitop100.cn/infomation/details/35076.html"),
    ("AI 短剧第三年：下一个竞争点是什么？（流媒体网，2026-11）",
     "https://vv.lmtw.com/mzw/content/detail/id/260541"),
    ("短剧出海狂飙：36 亿市场里，只有少数人真正赚到钱（OFweek/博望财经，2026-05）",
     "https://m.ofweek.com/ai/2026-05/ART-201713-8420-30687907.html"),
    ("万播收益从百元跌到五元，微短剧产业如何在洗牌中找新活法（今日头条，2026-11）",
     "https://www.toutiao.com/article/7713487126553182730/"),
    ("北京黑马强攻 AI 短剧，年入过百亿（今日头条/21 世纪经济报道，2026-11）",
     "https://www.toutiao.com/article/7712883410556994084/"),
    ("一撤一补，字节腾讯反向操作背后，短剧赛道正在分叉（36氪，2026-10）",
     "https://36kr.com/p/4038119359895428"),
    ("谁能在 AI 短剧浪潮中脱颖而出（今日头条，2025-12）",
     "https://www.toutiao.com/article/7583904783250014783/"),
    ("2026 短剧出海：淘汰赛加速，谁主沉浮？（CBNData/霞光社，2026-01）",
     "https://m.cbndata.com/information/294947"),
    ("短剧上线 49 万部仅 1.3% 达标，AI 如何改写千亿游戏？（商业时报，2026-11）",
     "https://businesstimescn.com/articles/633085.html"),
]
for i, (name, url) in enumerate(sources, 1):
    p = doc.add_paragraph()
    r = p.add_run(f"{i}. {name}")
    r.font.size = Pt(10)
    p2 = doc.add_paragraph()
    r2 = p2.add_run(url)
    r2.font.size = Pt(9)
    r2.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    p2.paragraph_format.space_after = Pt(8)

p = doc.add_paragraph()
r = p.add_run("注：以上数据来自公开报道，用于方向判断；具体立项前建议对关键数字做二次核实。")
r.font.size = Pt(9)
r.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

out = "/Users/shaneson/AiVideo/移动端视频生成与短剧产品方向建议.docx"
doc.save(out)
print("saved:", out)