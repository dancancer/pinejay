import os
import sys

__version__ = "0.1.0"
# onnxruntime 1.29 起默认把使用数据发给微软。这里不发任何东西；要在它载入之前设好，所以放在最前面
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
if sys.platform == "win32":
    # Windows 版不认上面的开关：它写进系统的诊断通道，发不发由系统定。只有它自己测试用的这个开关能让它一条都不写
    os.environ["ORT_RUNNING_UNIT_TESTS"] = "1"
