# -*- coding: utf-8 -*-
"""生成三品类选品打分工作表（窄缝收纳 / 美妆工具 / 宠物窝）。"""
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.formatting.rule import CellIsRule
from openpyxl.utils import get_column_letter

ACCENT = "1F4E79"
HEADER_FILL = PatternFill("solid", fgColor=ACCENT)
PREFILL = PatternFill("solid", fgColor="EAF1F8")
INPUT_FILL = PatternFill("solid", fgColor="FFF9E6")
GREEN = PatternFill("solid", fgColor="C6EFCE")
RED = PatternFill("solid", fgColor="FFC7CE")
THIN = Border(*[Side(style="thin", color="BFBFBF")] * 4)

wb = Workbook()

# ============ Sheet 1: 使用说明 ============
ws = wb.active
ws.title = "使用说明"
ws.sheet_view.showGridLines = False
ws.column_dimensions["A"].width = 22
ws.column_dimensions["B"].width = 95

def title(ws, cell, text):
    ws[cell] = text
    ws[cell].font = Font(bold=True, size=14, color=ACCENT)

title(ws, "A1", "AI 短剧带货选品工作表")
ws["A2"] = "品类：窄缝收纳 / 美妆工具 / 宠物窝 ｜ 整理日期：2026-12-01"
ws["A2"].font = Font(size=10, color="808080")

rows = [
    ("", ""),
    ("使用流程", "① 打开巨量百应 buyin.jinritemai.com → 精选联盟 → 选品广场，按各品类表里的搜索关键词找品；"
                "② 把查到的数据填入黄色单元格（D~M 列）；③ N 列硬门槛、O 列综合分自动计算；"
                "④ 硬门槛=通过 且 综合分≥80 的品加入橱窗；⑤ 淘宝侧同步在大淘客/好单库核对高佣同款。"),
    ("", ""),
    ("硬门槛（N列自动判定）", "商家体验分≥90；好评率≥90%；佣金率 12%~25%；月销 1000~30000 件；"
                          "支持48小时发货+运费险；退货/质量风险≠高。任一不达标=不通过。"),
    ("", ""),
    ("综合分权重（满分100）", "佣金率 20 分（25%封顶）｜7天销量趋势 20 分（涨20/平10/跌0）｜体验分 15 分｜"
                          "好评率 15 分｜月销健康度 10 分（1000~30000 得10，否则5）｜退货风险 10 分（低10/中5/高0）｜"
                          "AI画面适配度 10 分（1~5 打分×2）"),
    ("", ""),
    ("数据去哪查", "佣金/月销/体验分/好评率/发货：选品广场商品详情页（近7/30/90天趋势）；"
                "搜索热度：巨量算数 trend.oceanengine.com；竞品带货情况：蝉妈妈免费榜单/新抖低粉爆款；"
                "淘宝侧佣金与销量：淘宝联盟 pub.alimama.com、大淘客 dataoke.com、好单库 haodanku.com"),
    ("", ""),
    ("AI 特别检查", "① 淘宝光合平台部分类目不支持 AI 内容挂品，挂链失败提示会写明，先确认类目允许；"
                 "② 选定品后向商家要商品多角度实拍图（或自购样品拍摄），喂入 AiVideo 参考图流程锁外观；"
                 "③ 成片默认烧「广告」+「本内容由AI生成」双标识；④ 台词机检过广告法敏感词（极限词/功效词）。"),
    ("", ""),
    ("品类红线", "美妆只做工具（刷/粉扑/洗脸巾），严禁美白祛斑祛痘功效护肤品；宠物只做窝/垫/用品，不碰主粮（品牌垄断）；"
               "收纳避开玻璃陶瓷易碎款，优先≤500g 轻量塑料款；所有品不宣称疗效/助眠等功效。"),
    ("", ""),
    ("起步建议", "三个品类建议分账号测试（家居号/美妆号/萌宠号），避免人群标签混乱；"
               "每品类先选 1 个综合分最高的品，做 1 部 3 集迷你剧 + 5 条切片再下结论。"),
]
r = 3
for k, v in rows:
    ws[f"A{r}"] = k
    ws[f"A{r}"].font = Font(bold=True, size=11)
    ws[f"A{r}"].alignment = Alignment(vertical="top", wrap_text=True)
    ws[f"B{r}"] = v
    ws[f"B{r}"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[r].height = 46 if v else 8
    r += 1

# ============ 品类表 ============
HEADERS = ["候选品", "选品广场搜索词", "规格/避坑要点", "店铺名", "价格(元)", "佣金率(%)",
           "月销(件)", "7天趋势", "体验分", "好评率(%)", "48h发货+运费险", "退货风险",
           "AI适配(1-5)", "硬门槛", "综合分", "备注"]
WIDTHS = [22, 24, 34, 16, 10, 10, 10, 9, 9, 10, 14, 9, 11, 9, 9, 20]

CATEGORIES = {
    "窄缝收纳": [
        ("窄缝收纳盒(5-8cm)", "窄缝收纳盒 夹缝置物架", "塑料轻量≤500g；量好缝隙宽度再定规格；避易碎材质"),
        ("抽屉自由裁剪分隔板", "抽屉分隔板 自由裁剪", "可裁剪是核心卖点；看差评是否易变形/毛边"),
        ("水槽下可伸缩置物架", "水槽下置物架 可伸缩", "承重与防锈是差评重灾区；选免安装款"),
        ("夹缝小推车(带轮)", "夹缝小推车 窄缝收纳车", "客单略高(30-80元)；轮子顺滑度看问大家"),
        ("免打孔缝隙壁挂架", "免打孔缝隙置物架 壁挂", "免钉胶承重验证；脱落差评多直接放弃"),
    ],
    "美妆工具": [
        ("化妆刷套装(带收纳盒)", "化妆刷套装 收纳盒", "刷毛材质标注清晰；掉毛差评是红线"),
        ("粉扑/美妆蛋组合装", "粉扑 美妆蛋 套装", "高复购消耗品；吃粉/开裂差评筛查"),
        ("一次性洗脸巾(加厚)", "洗脸巾 一次性 加厚", "复购最高；荧光剂/掉絮差评一票否决"),
        ("化妆刷清洗盒", "化妆刷清洗盒 清洁器", "新奇特小件；演示前后对比出片"),
        ("束发带/化妆发带", "束发带 化妆发带", "低客单凑单品；弹性/勒痕看评价"),
    ],
    "宠物窝": [
        ("封闭式深睡猫窝(冬)", "猫窝 冬季 封闭式 深睡", "12月当季；可拆洗是刚需；尺寸标注清晰"),
        ("自发热宠物垫(免插电)", "宠物自发热垫 免插电", "免插电=无资质坑；发热原理需商家说明"),
        ("行军床式狗窝(防潮)", "狗窝 行军床 防潮", "离地防潮卖点清晰；承重/咬坏差评筛查"),
        ("毛毡猫洞/猫屋", "猫洞 毛毡猫窝", "造型出片、AI萌系奇幻适配度高；掉毛/异味差评"),
        ("圆形保暖狗窝(毛绒)", "狗窝 冬季 保暖 圆形", "填充饱满度实物差异是退货主因；要实拍图"),
    ],
}

for name, candidates in CATEGORIES.items():
    s = wb.create_sheet(name)
    s.sheet_view.showGridLines = False
    s.freeze_panes = "D2"
    for i, w in enumerate(WIDTHS, 1):
        s.column_dimensions[get_column_letter(i)].width = w
    for i, h in enumerate(HEADERS, 1):
        c = s.cell(row=1, column=i, value=h)
        c.font = Font(bold=True, color="FFFFFF", size=10)
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = THIN
    s.row_dimensions[1].height = 30

    for idx, (prod, kw, note) in enumerate(candidates):
        r = idx + 2
        s.row_dimensions[r].height = 34
        s.cell(row=r, column=1, value=prod).fill = PREFILL
        s.cell(row=r, column=2, value=kw).fill = PREFILL
        s.cell(row=r, column=3, value=note).fill = PREFILL
        for col in range(1, 17):
            cell = s.cell(row=r, column=col)
            cell.border = THIN
            cell.alignment = Alignment(wrap_text=True, vertical="center",
                                       horizontal="center" if col >= 4 else "left")
            cell.font = Font(size=10)
            if 4 <= col <= 13 or col == 16:
                cell.fill = INPUT_FILL
        # 硬门槛
        s.cell(row=r, column=14, value=(
            f'=IF(COUNTA(D{r}:M{r})=0,"",IF(AND(I{r}>=90,J{r}>=90,F{r}>=12,F{r}<=25,'
            f'G{r}>=1000,G{r}<=30000,K{r}="是",L{r}<>"高"),"通过","不通过"))'))
        # 综合分
        s.cell(row=r, column=15, value=(
            f'=IF(COUNTA(D{r}:M{r})=0,"",ROUND('
            f'IF(F{r}="",0,MIN(F{r}/25,1)*20)'
            f'+IF(H{r}="",0,IF(H{r}="涨",20,IF(H{r}="平",10,0)))'
            f'+IF(I{r}="",0,MIN(I{r}/100,1)*15)'
            f'+IF(J{r}="",0,MIN(J{r}/100,1)*15)'
            f'+IF(G{r}="",0,IF(AND(G{r}>=1000,G{r}<=30000),10,5))'
            f'+IF(L{r}="",0,IF(L{r}="低",10,IF(L{r}="中",5,0)))'
            f'+IF(M{r}="",0,M{r}/5*10),1))'))
        s.cell(row=r, column=14).font = Font(bold=True, size=10)
        s.cell(row=r, column=15).font = Font(bold=True, size=10)

    last = len(candidates) + 1
    # 下拉
    dv_trend = DataValidation(type="list", formula1='"涨,平,跌"', allow_blank=True)
    dv_yn = DataValidation(type="list", formula1='"是,否"', allow_blank=True)
    dv_risk = DataValidation(type="list", formula1='"低,中,高"', allow_blank=True)
    dv_ai = DataValidation(type="list", formula1='"1,2,3,4,5"', allow_blank=True)
    for dv in (dv_trend, dv_yn, dv_risk, dv_ai):
        s.add_data_validation(dv)
    dv_trend.add(f"H2:H{last}")
    dv_yn.add(f"K2:K{last}")
    dv_risk.add(f"L2:L{last}")
    dv_ai.add(f"M2:M{last}")
    # 条件格式
    s.conditional_formatting.add(f"O2:O{last}",
        CellIsRule(operator="greaterThanOrEqual", formula=["80"], fill=GREEN))
    s.conditional_formatting.add(f"N2:N{last}",
        CellIsRule(operator="equal", formula=['"不通过"'], fill=RED))
    s.conditional_formatting.add(f"N2:N{last}",
        CellIsRule(operator="equal", formula=['"通过"'], fill=GREEN))

# ============ 30天行动清单 ============
s = wb.create_sheet("30天行动清单")
s.sheet_view.showGridLines = False
for col, w in zip("ABCDE", [10, 46, 40, 12, 24]):
    s.column_dimensions[col].width = w
headers = ["周", "动作", "交付物", "状态", "备注"]
for i, h in enumerate(headers, 1):
    c = s.cell(row=1, column=i, value=h)
    c.font = Font(bold=True, color="FFFFFF")
    c.fill = HEADER_FILL
    c.border = THIN
plan = [
    ("第1周", "抖音开橱窗(个人号0粉可开)+淘宝联盟/逛逛开权限；按本表三品类各查3-5个候选品并打分",
     "账号权限就绪；每品类1个≥80分且硬门槛通过的定品", "未开始", "保证金建议交500元解锁完整权限"),
    ("第2周", "向定品商家要商品多角度实拍图(或购样自拍)；建商品资产库；AiVideo产第一部3集迷你剧+5条切片；逛逛先发(零粉可挂链)",
     "第一笔可归因成交数据", "未开始", "成片烧广告+AI双标识；台词过敏感词机检"),
    ("第3周", "按3秒完播率/商品点击率/GPM迭代钩子；抖音日更切片冲1000有效粉",
     "验证出1个高点击剧情模板", "未开始", "同品至少测3种钩子再下结论"),
    ("第4周", "抖音解锁短视频挂车；复制模板做第2、3品类剧；复盘三品类GPM定主攻方向",
     "第一个可复制的带货剧配方+主攻品类结论", "未开始", "佣金确认收货后结算，退货扣回"),
]
for idx, row in enumerate(plan, 2):
    s.row_dimensions[idx].height = 48
    for j, v in enumerate(row, 1):
        c = s.cell(row=idx, column=j, value=v)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        c.border = THIN
        c.font = Font(size=10)
dv_status = DataValidation(type="list", formula1='"未开始,进行中,已完成"', allow_blank=True)
s.add_data_validation(dv_status)
dv_status.add("D2:D5")

out = "/Users/shaneson/AiVideo/选品工作表-窄缝收纳-美妆工具-宠物窝.xlsx"
wb.save(out)
print("saved:", out)