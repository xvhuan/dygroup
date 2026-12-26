from dotenv import dotenv_values
from openai import DefaultHttpxClient, OpenAI

client = OpenAI(base_url="http://127.0.0.1:6767/v1",
                http_client=DefaultHttpxClient(trust_env=False),
                api_key=dotenv_values(".env")["API_KEY"], max_retries=0, timeout=75)
model = client.models.list().data[0].id
print(model)
reply = client.chat.completions.create(
    model=model, messages=[{"role": "user", "content": "你是谁？"}], stream=False)
print(reply.choices[0].message.content)
