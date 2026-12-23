import os

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model

load_dotenv()

model = init_chat_model(
    model="claude-haiku-5-5",
    model_provider="anthropic",
    api_key=os.getenv("ANTHROPIC_API_KEY"),
    max_tokens=1024,  # 回答的長度上限，避免意外花太多錢
    thinking={"type": "disabled"},  # 先關閉思考模式，回答才會是單純的文字
)
