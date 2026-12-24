"""算出“跟什么话都像”的那部分，供按画面搜索时减掉。换模型后重跑一次：
cd server && uv run python ../tools/search/common.py <数据目录> <standard 或 accurate>
"""
import sys

import numpy as np

from pinejay import config, embed

# 照片里常见的内容，覆盖得越广越好
WORDS = ("一张照片 人像 一群人合影 小孩 猫 狗 鸟 花 树林 山 雪 大海 沙滩 湖水 河流 天空 云 日落 夜景 城市高楼 街道 汽车 火车 飞机 船 桥 房子 古建筑 教堂 寺庙 雕像 "
          "室内房间 家具 餐厅 食物 水果 饮料 蔬菜 书 文字 屏幕截图 电脑 手机 衣服 运动 舞台演出 节日灯光 动物园 昆虫 草地 沙漠 石头 田野 雨天 雾 黑白照片 特写 航拍 地图 玩具").split()

if __name__ == "__main__":
    model = embed.reader(config.load(sys.argv[1]), embed.MODELS[sys.argv[2]])
    np.save(embed.Path(embed.__file__).parent / "data" / f"common-{model.model.name}.npy", np.mean([model.text(w) for w in WORDS], axis=0).astype(np.float32))
