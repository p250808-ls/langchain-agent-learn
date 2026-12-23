# %% 送出第一個問題
response = model.invoke("用一句話說明什麼是虛擬環境")
print(response.content)

# %% 看這次用了多少 token
print(response.usage_metadata)
