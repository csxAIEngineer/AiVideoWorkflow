# -*- coding: utf-8 -*-
"""用项目自带 MiniMax-H3-Image 生成窄缝收纳盒电商白底图（概念参考图）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from AI.minimax_api.image import MiniMaxImageClient

PROMPT = (
    "电商产品白底图，商业产品摄影：一个白色五层窄缝收纳盒（夹缝置物架），"
    "纤细高挑的立式造型，宽度很窄，五层半透明磨砂层板，底部四个小型万向轮，"
    "顶层放一条折叠毛巾和一小瓶洗护用品作点缀。正面偏45度视角，产品完整居中，"
    "纯白无缝背景，柔和影棚布光，底部轻微自然投影，边缘清晰，材质真实，"
    "高清细节，无文字，无水印，无人物，无品牌标识。"
)

def main():
    client = MiniMaxImageClient(env_path=str(ROOT / ".env"))
    task = client.submit_image(PROMPT, size="1024x1024")
    result = client.get_result(task.id)
    dest = ROOT / "output" / "窄缝收纳盒-白底图.png"
    client.download_image(result.url, str(dest))
    print("saved:", dest)
    if result.revised_prompt:
        print("revised_prompt:", result.revised_prompt[:300])

if __name__ == "__main__":
    main()