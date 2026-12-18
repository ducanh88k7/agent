"""Đo độ trễ Gemini cho model đang cấu hình trong .env: mặc định vs thinking tối thiểu vs kiểu gọi của router."""
import os
import time

from dotenv import load_dotenv

load_dotenv()
from google import genai
from google.genai import types

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
model = os.environ["MAIN_MODEL"]
prompt = ("Sinh viên phải nộp đơn bảo lưu học tập trước thời điểm bắt đầu học kỳ ít nhất 2 tuần (14 ngày). " * 30
          + "\nHạn nộp đơn bảo lưu là khi nào?")


def run(name, make_cfg):
    t = time.time()
    try:
        r = client.models.generate_content(model=model, contents=prompt, config=make_cfg())
        u = r.usage_metadata
        print(f"{name:<28} {time.time() - t:5.1f}s | out={u.candidates_token_count} thoughts={getattr(u, 'thoughts_token_count', None)}")
    except Exception as e:  # noqa: BLE001
        print(f"{name:<28} LỖI sau {time.time() - t:.1f}s -> {str(e)[:160]}")


print("model:", model)
run("mặc định", lambda: types.GenerateContentConfig())
run("mặc định (lần 2)", lambda: types.GenerateContentConfig())
run("thinking_level=minimal", lambda: types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_level="minimal")))
run("kiểu router (JSON, temp 0)", lambda: types.GenerateContentConfig(temperature=0.0, response_mime_type="application/json", max_output_tokens=400))