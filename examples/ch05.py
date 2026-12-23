# %% 感受一次等全部寫完
from langchain_core.messages import HumanMessage

messages = [HumanMessage(content="寫一個 300 字的小故事，主角是一隻迷路的貓")]
print(model.invoke(messages).content)

# %% 改成一段一段出現
for chunk in model.stream(messages):
    print(chunk.content, end="")

# %% 邊顯示，邊存下完整回答
full = ""
for chunk in model.stream(messages):
    print(chunk.content, end="")
    full += chunk.content
print("\n\n總共", len(full), "個字")
