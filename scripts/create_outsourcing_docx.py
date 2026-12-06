# -*- coding: utf-8 -*-
"""生成《AI 短剧带货·电商运营外包协作手册》Word 文档。"""
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn

EA = "微软雅黑"
LATIN = "Calibri"
ACCENT = RGBColor(0x1F, 0x4E, 0x79)


def set_font(style, size=None, bold=None, color=None):
    f = style.font
    f.name = LATIN
    if size: f.size = Pt(size)
    if bold is not None: f.bold = bold
    if color: f.color.rgb = color
    rpr = style.element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rf)
    rf.set(qn("w:eastAsia"), EA)


def para(doc, text, bold_prefix=None):
    p = doc.add_paragraph()
    if bold_prefix:
        p.add_run(bold_prefix).bold = True
    p.add_run(text)
    return p


def bullet(doc, text, bold_prefix=None):
    p = doc.add_paragraph(style="List Bullet")
    if bold_prefix:
        p.add_run(bold_prefix).bold = True
    p.add_run(text)
    return p


def table(doc, headers, rows, widths):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Light Grid Accent 1"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = ""
        c.paragraphs[0].add_run(h).bold = True
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = str(v)
    for r in t.rows:
        for i, w in enumerate(widths):
            r.cells[i].width = Cm(w)
    for r in t.rows:
        for c in r.cells:
            for p in c.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(9.5)
    doc.add_paragraph()
    return t


doc = Document()
for s in doc.sections:
    s.top_margin = Cm(2.2); s.bottom_margin = Cm(2.2)
    s.left_margin = Cm(2.4); s.right_margin = Cm(2.4)

set_font(doc.styles["Normal"], size=10.5)
doc.styles["Normal"].paragraph_format.space_after = Pt(5)
doc.styles["Normal"].paragraph_format.line_spacing = 1.25
set_font(doc.styles["Title"], size=22, bold=True, color=ACCENT)
set_font(doc.styles["Heading 1"], size=15, bold=True, color=ACCENT)
set_font(doc.styles["Heading 2"], size=12.5, bold=True, color=ACCENT)
set_font(doc.styles["Heading 3"], size=11, bold=True)
set_font(doc.styles["List Bullet"], size=10.5)

doc.add_heading("AI 短剧带货 · 电商运营外包协作手册", level=0)
p = doc.add_paragraph()
r = p.add_run("分工边界：视频生成归甲方，电商运营归乙方 ｜ 版本 v1.0 ｜ 2026-12-02")
r.font.size = Pt(10); r.font.color.rgb = RGBColor(0x60, 0x60, 0x60)

# ===== 0 总则 =====
doc.add_heading("〇、协作总则", level=1)
para(doc, "本项目做「AI 短剧 + CPS 挂链带货」：用 AI 生成带货短剧，在抖音/淘宝逛逛挂精选联盟或淘宝联盟商品链接，"
          "按成交赚佣金，不囤货、不发货、不做售后。现将除视频生成外的全部电商运营工作外包给乙方（同学），特制定本手册。")
bullet(doc, "甲方（你）：视频生成全链路——剧本、商品/角色资产、分镜、AI 出图出片、剪辑切片、合规标识烧录、内容机检。", bold_prefix="分工边界：")
bullet(doc, "乙方（同学）：选品调研、商家建联与谈判执行、样品采购与实拍、账号权限办理、发布挂链与评论区维护、数据回收与周报、结算对账。", bold_prefix="")
bullet(doc, "账号实名主体、保证金与结算账户归甲方所有；乙方以授权/子账号方式操作，不持有支付密码。", bold_prefix="资产归属：")
bullet(doc, "一切佣金以平台后台净结算为准（确认收货后结算、退货扣回），双方可见后台数据，按月对账。", bold_prefix="结算透明：")
bullet(doc, "先跑通 30 天最小闭环再谈放大；任何付费授权费、培训费、站外交易一律拒绝。", bold_prefix="启动原则：")

# ===== 1 分工矩阵 =====
doc.add_heading("一、分工矩阵", level=1)
table(doc,
      ["事项", "负责方", "交付物", "节奏"],
      [
          ("选品调研与打分", "乙方", "选品工作表填写完整，每品类≥3个候选、≥1个≥80分且硬门槛通过", "每周"),
          ("商家建联与谈判执行", "乙方", "建联记录表；素材包+授权留证；定向佣金结果报甲方确认", "持续"),
          ("样品采购与实拍", "乙方", "样品+白底3角度+场景2张实拍图，移交甲方", "定品后3天内"),
          ("账号权限与保证金", "乙方办理/甲方出资", "抖音橱窗、淘宝联盟/逛逛权限就绪", "第1周一次性"),
          ("商品资产库与参考图锁外观", "甲方", "商品资产入 AiVideo 资产库", "收到实拍图后"),
          ("剧本/分镜/出片/切片/双标识烧录", "甲方", "成片+≥5条切片+机检通过清单", "每品每周1部剧"),
          ("发布挂链与评论区维护", "乙方", "发布记录（平台/标题/挂链商品/时间）", "日更切片"),
          ("发布前合规复核", "乙方", "复核清单签字（双标识/挂链同款/类目允许AI）", "每条发布前"),
          ("数据回收与周报", "乙方", "72小时数据表+周报", "每条72小时/每周"),
          ("结算对账与分配", "双方", "月度对账单（后台净结算截图）", "每月"),
          ("佣金率/合作条款决策", "甲方", "定向佣金接受与否、品牌定制报价", "按需"),
      ],
      [4.6, 2.6, 6.4, 2.4])

# ===== 2 乙方 SOP =====
doc.add_heading("二、乙方工作 SOP", level=1)

doc.add_heading("2.1 选品调研", level=2)
para(doc, "工具：巨量百应 buyin.jinritemai.com → 精选联盟 → 选品广场（主）；淘宝联盟 pub.alimama.com、"
          "大淘客 dataoke.com、好单库 haodanku.com（淘宝侧）；巨量算数 trend.oceanengine.com 看趋势；"
          "蝉妈妈免费榜/新抖看竞品。第三方数据为估算，精确数字以官方后台为准。")
para(doc, "搜索词（商家标题用词，勿用「窄缝收纳盒」）：夹缝收纳柜、缝隙置物架、夹缝小推车、窄缝柜、"
          "洗衣机夹缝架、冰箱夹缝置物架、夹缝架 五层 带轮。美妆工具搜：化妆刷套装、粉扑、洗脸巾、化妆刷清洗盒；"
          "宠物窝搜：猫窝 冬季 封闭式、宠物自发热垫 免插电、狗窝 行军床、毛毡猫窝。")
para(doc, "硬门槛（任一不达标放弃）：商家体验分≥90；好评率≥90%；佣金率12%–25%；月销1000–30000件；"
          "48小时发货+运费险+7天无理由；退货/质量风险非高。综合分按《选品工作表》自动计算，≥80分方可进入建联。")
bullet(doc, "翻「问大家」与差评：质量/货不对板差评集中的一票否决。")
bullet(doc, "淘宝侧确认该类目允许 AI 内容挂品（光合平台部分类目限制，挂链失败提示会写明）。")
bullet(doc, "红线：美妆只做工具不碰功效护肤品；宠物只做窝/垫/用品不碰主粮；收纳避易碎款。")

doc.add_heading("2.2 商家建联与谈判", level=2)
para(doc, "路径：选品广场商品页→联系商家/百应建联；抖音商品页→进店→客服；1688 工厂旺旺。"
          "候选商家：白牌高佣店（选品广场筛选浮出，CPS 主战场）；懒角落（抖音旗舰店，品牌定制向）；"
          "帅仕官方旗舰店（抖音厨房收纳活跃）；禧天龙/百露（品牌旗舰，素材全佣金低）。")
para(doc, "建联消息模板：", bold_prefix="")
p = doc.add_paragraph()
r = p.add_run("您好，我是做 AI 短剧带货的创作者团队，这是为贵店这款商品制作的推广短剧：[视频链接]。"
              "目前数据：播放 X、完播 X%、商品点击 X%（无数据时改为：这是样片，计划按此模板批量产剧推广）。"
              "想申请：① 商品实拍素材包及使用授权；② 定向佣金计划（期望 20%+）；③ 免费申样/新品优先合作。"
              "我们可按周供片、切片矩阵分发，期待长期合作。")
r.font.size = Pt(10)
bullet(doc, "谈判顺序：先要素材包+授权（零成本）→ 再谈定向佣金（出单后更有底气）→ 申样放最后。同品类谈 2–3 家，谁佣金高素材全主推谁。")
bullet(doc, "授权留证：聊天记录/邮件保存素材使用授权；无授权不用商家图与商标。")
bullet(doc, "红线：不付任何授权费/培训费（官方渠道全免费）；不接受站外结算；佣金条款变更报甲方确认后再答应。")
para(doc, "建联记录表字段：日期｜店铺名｜平台｜联系人/渠道｜商品链接｜普通佣金｜定向佣金｜素材包有无｜授权留证｜申样结果｜状态｜下一步。")

doc.add_heading("2.3 样品采购与实拍", level=2)
para(doc, "优先 1688 源头厂按出厂价买样（10–20 元/件）：台州市品唤塑业（黄岩，夹缝架5层带轮，一件代发）、"
          "台州塔蒙家居（夹缝小推车/夹缝收纳架）、台州富达塑业、霸州果然家具（金属推车）。"
          "顺带问工厂客服「你们给哪些抖音店供货」，反查下游店铺名回选品广场搜店。")
para(doc, "实拍规格（移交甲方做参考图）：白底正面/侧面/俯视 3 张 + 使用场景 2 张；光线均匀、商品完整、"
          "与在售款颜色规格一致；每组图附商品链接与规格说明。预算：三品类合计 100–200 元，甲方报销。")

doc.add_heading("2.4 账号权限办理", level=2)
bullet(doc, "抖音：个人号实名（甲方身份）→ 搜「电商带货」→ 立即加入 → 0 粉可开橱窗；保证金 500 元甲方出资；"
            "注意：短视频挂车需 1000 有效粉丝、直播挂车 200，前 1000 粉阶段用橱窗+评论区引导。")
bullet(doc, "淘宝：淘宝联盟实名+绑支付宝（甲方）→ 绑定推广位；手机淘宝→我的→创作中心→开通逛逛（零粉可视频挂链，首发主阵地）。")
bullet(doc, "视频号/快手：纯达人短视频挂车均需 1000 有效粉丝，第二阶段再开。")
bullet(doc, "安全：实名与结算账户归甲方；乙方用平台授权的子账号/运营者权限操作；不共享支付密码；不买粉不刷单（平台核有效粉丝）。")

doc.add_heading("2.5 发布挂链与评论区", level=2)
bullet(doc, "顺序：淘宝逛逛先发（零粉挂链、离成交近）→ 抖音（橱窗/评论区引导，满 1000 有效粉后挂车）。")
bullet(doc, "发布前复核清单：① 成片含「广告」+「本内容由AI生成」双标识；② 挂链商品与视频商品同款同规格；"
            "③ 类目允许 AI 内容；④ 标题无极限词（最/第一/必备/神器/全网最低）与功效词；⑤ 台词卖点与商品资质一致。")
bullet(doc, "标题带搜索词（小户型收纳/窄缝收纳/租房好物）；每条视频挂 1–3 个链接；同一成片剪两版开头做 A/B（不同时段/平台）。")
bullet(doc, "评论区置顶模板：「收纳盒在视频下方链接/我橱窗，8cm 缝隙先量好宽度再拍」（量宽提示降退货）。")
bullet(doc, "发布记录字段：日期｜平台｜标题｜挂链商品｜版本(A/B)｜播放｜3秒完播｜完播｜点击｜成交｜佣金。")

doc.add_heading("2.6 数据回收与周报", level=2)
para(doc, "每条发布后 72 小时回收：3 秒完播率（及格≥40%）、整体完播率（≥15%）、商品点击率（≥3%）、"
          "GPM 千次播放成交（≥50 元）、成交单数与佣金。低于及格线的动作：换开头/砍时长/卖点前置/查详情页或换品。")
para(doc, "周报模板（每周一交甲方）：① 本周发布清单与数据表；② 各品类最佳钩子与结论；③ 建联进展与佣金条款变化；"
          "④ 结算与退货扣回明细；⑤ 下周选品/建联/发布计划；⑥ 需甲方决策事项。")

doc.add_heading("2.7 结算对账", level=2)
para(doc, "佣金在订单确认收货后结算（T+N），退货扣回。乙方每月 5 日前导出上月平台后台净结算明细"
          "（巨量百应/淘宝联盟），附截图，与甲方对账后按约定比例分配。任何私下转账结算不接受。")

# ===== 3 交接界面 =====
doc.add_heading("三、双方交接界面", level=1)
table(doc,
      ["方向", "交接内容", "时限"],
      [
          ("乙方→甲方", "定品信息（链接/佣金/规格）+ 样品实拍图组 + 素材包与授权留证", "定品后3天内"),
          ("乙方→甲方", "商家定向佣金条款、品牌定制意向（供甲方决策）", "谈成当日"),
          ("甲方→乙方", "成片+≥5条切片+机检通过清单+建议标题/话题", "每品每周"),
          ("甲方→乙方", "商品资产变更通知（换品/换款时重拍参考图需求）", "变更当日"),
          ("双方", "周会30分钟：数据复盘+下周计划+决策事项", "每周一"),
      ],
      [3.0, 10.0, 3.0])

# ===== 4 报酬 =====
doc.add_heading("四、报酬与分配建议（双方协商后书面确认）", level=1)
bullet(doc, "方案A（推荐起步）：无底薪，CPS 净佣金分成——乙方 30%–40%，甲方 60%–70%（甲方承担生成算力与样品成本）。", bold_prefix="")
bullet(doc, "方案B：小额月度补贴（如 500–800 元）+ 净佣金乙方 20%–25%，适合乙方投入时间较多时。")
bullet(doc, "品牌定制单（制作费收入）另议：建议甲方 70% / 乙方 30%（乙方负责商务与交付协调）。")
bullet(doc, "书面约定四件事：结算口径=平台后台净结算（退货扣回后）；结算周期=月结；数据双方可见；"
            "账号/保证金/结算账户归甲方，合作终止时权限收回。")
para(doc, "提醒：同学合作也要先小人后君子——分成比例、退出机制、账号归属写进一页纸协议，避免日后伤感情。")

# ===== 5 红线 =====
doc.add_heading("五、合规与风险红线（双方共同遵守）", level=1)
bullet(doc, "双标识：所有带货成片显著标「广告」+「本内容由AI生成」，不得删除隐匿。")
bullet(doc, "不编造：AI 不得生成销量数据、好评、检测报告、专家语录；不夸大商品效果（画面与实物一致）。")
bullet(doc, "不盗脸：未经书面授权不用可识别自然人形象；不碰明星换脸/声音克隆。")
bullet(doc, "不碰类目：医疗、保健、金融、功效护肤、宠物主粮、无资质食品。")
bullet(doc, "不刷量：不买粉、不刷单、不数据造假；不盲目投流（练手期只做自然流+小额测试）。")
bullet(doc, "不站外：一切交易与结算走平台；拒付授权费/培训费。")

# ===== 6 30天计划 =====
doc.add_heading("六、30 天启动计划（按分工）", level=1)
table(doc,
      ["周", "乙方动作", "甲方动作", "里程碑"],
      [
          ("第1周", "办权限；三品类各查3–5候选品打分；建联2–3家白牌店；1688买样",
           "搭商品资产库流程；准备立项模版", "权限就绪+每品类1个定品"),
          ("第2周", "收实拍图移交甲方；逛逛发布第一部剧+切片；回收72小时数据",
           "产第一部3集迷你剧+5切片（窄缝收纳）", "首笔可归因成交"),
          ("第3周", "按数据迭代标题/钩子；抖音日更冲1000有效粉；建联懒角落/帅仕",
           "按高点击模板产第2部剧", "验证1个高点击剧情模板"),
          ("第4周", "抖音解锁挂车；三品类数据复盘；出首份月度对账单",
           "复制模板做美妆/宠物剧；定主攻品类", "可复制配方+分配结算跑通"),
      ],
      [1.6, 6.0, 4.6, 3.8])

# ===== 7 附录 =====
doc.add_heading("七、附录：现有文件与工具清单", level=1)
bullet(doc, "《选品工作表-窄缝收纳-美妆工具-宠物窝.xlsx》：候选品/搜索词/硬门槛/自动打分/30天清单（乙方主用）。")
bullet(doc, "《docs/首支带货短视频制作包.md》：立项口令/分镜/资产提示词/合规清单/建联话术（甲方主用，乙方看建联与发布部分）。")
bullet(doc, "《移动端视频生成与短剧产品方向建议.docx》：项目背景与方向依据。")
bullet(doc, "数据网站：选品广场 buyin.jinritemai.com｜巨量算数 trend.oceanengine.com｜淘宝联盟 pub.alimama.com｜"
            "大淘客 dataoke.com｜好单库 haodanku.com｜蝉妈妈 chanmama.com｜新抖 xindou.newrank.cn。")
bullet(doc, "商家候选：懒角落/帅仕/禧天龙/百露（品牌）；1688：品唤/塔蒙/富达/果然（样品与反查）。")

p = doc.add_paragraph()
r = p.add_run("本手册为协作底稿，分成比例与权限安排以双方书面确认为准；平台规则以官方最新说明为准。")
r.font.size = Pt(9); r.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

out = "/Users/shaneson/AiVideo/docs/AI短剧带货-电商运营外包协作手册.docx"
doc.save(out)
print("saved:", out)