# %% 建立 Agent
from langchain.agents import create_agent

agent = create_agent(model)

# %% 送出問題，取出回答
from langchain_core.messages import HumanMessage, SystemMessage

messages = [
    SystemMessage(content="你是客服，用三句話以內回答。"),
    HumanMessage(content="商品七天內可以退貨嗎？"),
]

response = agent.invoke({"messages": messages})
print(response["messages"][-1].content)

# %% 改成逐字輸出
for token, metadata in agent.stream(
    {"messages": messages},
    stream_mode="messages",
):
    if token.content:
        print(token.content, end="")
