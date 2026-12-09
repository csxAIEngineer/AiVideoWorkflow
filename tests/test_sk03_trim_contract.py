"""SK-03 B 内容级 trimming 契约测试（agent-trim 新建）。

防止后续编辑把已精简的冗余重新塞回五个目标文件，或误删规范性语句：
- 每个文件必须小于 SK-03 基线字符数（只许减、不许涨回）；
- 关键规范句（铁律/阈值/负向词/机检编号/自检）必须仍在；
- 已删除的历史注记/来源标注不得回流。
纯文件读取，无网络、无 LLM、无 PG。
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "AI" / "skills" / "manju-laoli-skill"

# 基线（docs/reviews/sk03-baseline-2026-11-28.json，lead 测量）
BASELINE_CHARS = {
    "short-drama-director/references/model-adapters.md": 36580,
    "sd-asset-engine/references/character-portrait-templates.md": 23360,
    "sd-storyboard-engine/references/short-drama-camera-system.md": 24290,
    "sd-storyboard-engine/references/shot-economy-and-acting.md": 17611,
    "short-drama-director/references/acting-direction.md": 16547,
}

# 必须保留的规范性语句（每条规则至少一个代表句）
KEEP = {
    "short-drama-director/references/model-adapters.md": [
        "### 5.0 站位声明", "四要素", "轴线行", "禁瞬移", "摆位必入画", "单一方位权威",
        "严禁一切文学比喻词", "单人入画", "一镜一视线", "全场仅此 N 人",
        "3.8~4.5 字/秒", "1.15x~1.25x", "末尾裁除 6 帧", "开头固定删减 1 帧",
        "正例只准实证回收", "【待验证·未实拍】", "时段光影五件", "禁纯灰死黑",
        "以本段为准 / 覆盖参考图", "### 5.1 格式禁写清单", "跟随@谁",
        "### 5.2 对白语气规范", "每句语气 ≤3 个词", "麦克风能录到的 → 语气位",
        "### 6. 官方 API 契约", "doubao-seedance-2-5-260628", "4~30 秒",
        "中文提示词 ≤500 字、英文 ≤1000 词", "不支持上传含真人人脸的参考图",
        "C17", "C18", "C19", "C20", "C29", "C32",
    ],
    "sd-asset-engine/references/character-portrait-templates.md": [
        "## 七、角色资产板图面规则", "### 7.1", "### 7.11",
        "全图只允许一处渲染清晰可辨识的五官", "禁止「砍头」",
        "mosaic / pixelated / censored / 马赛克 / 像素化 / 打码",
        "duplicate front view panel, extra fifth panel", "headless figure, cropped head",
        "交付前自检七问", "≤8 词", "声纹波形", "featureless face, no facial features",
        "头顶至鞋", "全图共 4 格", "身份外观三件套", "反漂移清单",
    ],
    "sd-storyboard-engine/references/short-drama-camera-system.md": [
        "25%~40%", "C18n", "C17b", "常规镜头占比≤30%", "侧面（90°）≤15%",
        "大仰角与大俯角各≤3次/集", "荷兰角每集≤1镜", "景别占比预算表",
        "景别 → 焦段 逐级对照表", "变焦族四件套", "四轴联动矩阵", "三条组合级禁令",
        "10~15cm", "0.3~0.5 秒", "BASE_ANIME", "≤ 人物特写总数的 1/3", "同场连用 ≤2 次",
        "禁止连续3镜使用同一种运镜", "全片至少使用8种不同运镜方式", "全片 ≤1",
    ],
    "sd-storyboard-engine/references/shot-economy-and-acting.md": [
        "15s ≥6", "三秒铁律", "站桩说话禁令", "神态-动作供给库", "藏七分露三分",
        "回合制切镜", "C27d", "C27b/c/d", "重音：", "状态：", "C18b", "C32",
        "严禁背景音乐（BGM）", "180°轴线规则", "30°规则", "目标 ≤15 字",
        "已达成动作不得重演",
    ],
    "short-drama-director/references/acting-direction.md": [
        "表演是「压力下的行为」", "及物动词，指向对手", "2~4 次节拍变化", "180~280 字",
        "【待验证·未实拍】", "0.3~0.5 秒",
        "篇幅受 C3/闸门3 字数红线约束",
        "严禁把整份档案粘进投喂", "表演刻度 0~5", "4 档以上", "眼先于头",
    ],
}

# 已删除的历史注记/来源标注（不得回流）
GONE = {
    "short-drama-director/references/model-adapters.md": [
        "修此条的原因", "编号修正（2026-10-16）", "拉片实证病根", "来源核验（2026-09-15",
    ],
    "sd-asset-engine/references/character-portrait-templates.md": [
        "2026-10-10 两次口径修正", "2026-10-12 第五轮修正", "历史病灶（2026-10-09）",
    ],
    "sd-storyboard-engine/references/short-drama-camera-system.md": [
        "缺口由来", "修订沿革", "历史教训（2026-10-13）", "粉丝实测反馈并入",
    ],
    "sd-storyboard-engine/references/shot-economy-and-acting.md": [
        "粉丝稿 vs 本方稿", "用户原话", "2026-10-13 用户实测反馈新增",
    ],
    "short-drama-director/references/acting-direction.md": [
        "2026-10-14 粉丝 shotlist-builder 吸收", "执行者必学",
        # P2.5：按模型分档的字数表已从正文删掉（数字单源 = 路线包 → 能力卡），不许回流
        "2.0 ≤1900 字 / 2000 硬上限；2.5 ≤2600 字 / 3000 硬上限",
    ],
}


def _text(rel):
    return (SUITE / rel).read_text(encoding="utf-8")


class Sk03TrimContractTest(unittest.TestCase):
    def test_files_stay_below_baseline(self):
        for rel, baseline in BASELINE_CHARS.items():
            size = len(_text(rel).rstrip("\n"))
            self.assertLess(size, baseline, "%s 涨回基线之上（%d >= %d）" % (rel, size, baseline))

    def test_normative_sentences_kept(self):
        for rel, pins in KEEP.items():
            text = _text(rel)
            for pin in pins:
                self.assertIn(pin, text, "%s 缺少规范句：%s" % (rel, pin))

    def test_historical_noise_not_reintroduced(self):
        for rel, pins in GONE.items():
            text = _text(rel)
            for pin in pins:
                self.assertNotIn(pin, text, "%s 历史注记回流：%s" % (rel, pin))

    def test_section_numbering_intact(self):
        # 下游交叉引用按节号定位（§5.0.5b / §5.2 / §七 / §五·五 / §三·五 / §八·补 等）
        text = _text("short-drama-director/references/model-adapters.md")
        for heading in ("#### 5.0.1", "#### 5.0.2", "#### 5.0.3", "#### 5.0.4",
                        "#### 5.0.4b", "#### 5.0.4c", "#### 5.0.5 ", "#### 5.0.5b",
                        "#### 5.0.6", "### 5.1", "### 5.2", "#### 5.2.8"):
            self.assertIn(heading, text)
        portrait = _text("sd-asset-engine/references/character-portrait-templates.md")
        for i in range(1, 12):
            self.assertIn("### 7.%d " % i, portrait)
        camera = _text("sd-storyboard-engine/references/short-drama-camera-system.md")
        self.assertIn("### 三·五 · 形态 → 机位适配", camera)
        self.assertIn("### 7.1 主表", camera)
        self.assertIn("### 7.2 三条组合级禁令", camera)
        self.assertIn("### 7.3 自检", camera)
        economy = _text("sd-storyboard-engine/references/shot-economy-and-acting.md")
        for heading in ("## 三·补、", "## 三·补二、", "## 五·五、", "## 五·六、",
                        "## 五·七、", "## 六·补、", "## 八·补、"):
            self.assertIn(heading, economy)


if __name__ == "__main__":
    unittest.main()
