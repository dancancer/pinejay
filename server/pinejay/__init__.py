import os

__version__ = "0.1.0"
# onnxruntime 1.29 起默认把使用数据发给微软。这里不发任何东西；要在它载入之前设好，所以放在最前面
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
