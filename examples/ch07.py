# %% 分析網路上的圖片
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage

agent = create_agent(model)
IMAGE_URL = "https://example.com/receipt.png"  # 換成可以公開打開的圖片網址


def ask_about_image(url, question):
    message = HumanMessage(
        content=[
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": url}},
        ]
    )
    response = agent.invoke({"messages": [message]})
    return response["messages"][-1].content


print(ask_about_image(IMAGE_URL, "這張圖片裡有什麼？"))

# %% 把本機圖片轉成文字
import base64
from mimetypes import guess_type
from pathlib import Path


def image_to_data_url(path):
    file = Path(path)
    if not file.exists():
        raise FileNotFoundError(f"找不到圖片：{path}")
    mime = guess_type(file.name)[0]
    if mime is None or not mime.startswith("image/"):
        raise ValueError(f"這不是圖片檔：{path}")
    data = base64.b64encode(file.read_bytes()).decode("utf-8")
    return f"data:{mime};base64,{data}"


data_url = image_to_data_url("examples/receipt.png")
print(data_url[:40], "…")

# %% 分析本機圖片
answer = ask_about_image(
    data_url,
    "讀出這張收據的日期和總金額。看不清楚的地方，請寫「看不清楚」，不要猜。",
)
print(answer)
