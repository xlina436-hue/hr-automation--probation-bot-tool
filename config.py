import os
from dotenv import load_dotenv

# 加载 .env 文件中的环境变量
load_dotenv()

# 从环境变量中读取钉钉凭证，不再硬编码在代码中
DINGTALK_APP_KEY = os.getenv("DINGTALK_APP_KEY")
DINGTALK_APP_SECRET = os.getenv("DINGTALK_APP_SECRET")
DINGTALK_AGENT_ID = int(os.getenv("DINGTALK_AGENT_ID", 0))
