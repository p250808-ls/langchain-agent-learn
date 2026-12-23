# %% 先看沒有角色的回答
question = "商品七天內可以退貨嗎？"
print(model.invoke(question).content)

# %% 加上系統角色
from langchain_core.messages import HumanMessage, SystemMessage

messages = [
    SystemMessage(
        content="你是網路商店的客服。退貨規定：收到商品七天內、未拆封可以退貨。"
        "規定沒寫到的，請客人聯絡專人。用三句話以內回答。"
    ),
    HumanMessage(content=question),
]
print(model.invoke(messages).content)

# %% 讓程式讀得懂回答
labels = ["退貨", "物流", "其他"]
messages = [
    SystemMessage(content="判斷客人問題的類別。只能回答：退貨、物流、其他。不要加其他文字。"),
    HumanMessage(content=question),
]
label = model.invoke(messages).content.strip()
if label not in labels:
    label = "其他"  # AI 沒照格式回答時，交給人處理
print("類別：", label)
