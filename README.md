# ONE AI COMPANY — ONE-000

Khung thử nghiệm local: FastAPI, Next.js và PostgreSQL độc lập. Không dùng dữ liệu thật hoặc mật khẩu mẫu cho production. `/health` chỉ báo tiến trình API đang phản hồi, không kiểm tra PostgreSQL; trang web kiểm tra API lúc tải trang và cần tải lại để cập nhật.

## Yêu cầu và chạy
Cần Git, Docker Engine và Docker Compose v2, kết nối tải image/dependency. Tại thư mục gốc bản clone sạch:

```sh
cp .env.example .env
docker compose up --build -d
docker compose ps
curl -f http://localhost:8000/health
```

Trên PowerShell thay `cp` bằng `Copy-Item .env.example .env`. Mở http://localhost:3000 và xác nhận API đang phản hồi. Chạy `docker compose stop api`, tải lại trang và xác nhận thông báo không kết nối; sau đó `docker compose start api`. `docker compose ps` cho thấy db healthy sau khi kiểm tra sẵn sàng. Các dịch vụ không kết nối cơ sở dữ liệu trong ticket này.

Dừng không xóa dữ liệu: `docker compose down`. Để reset toàn bộ dữ liệu PostgreSQL thử nghiệm của project này: `docker compose down -v` (xóa volume, không thể hoàn tác). Không dùng lệnh reset nếu volume chứa dữ liệu cần giữ.

## Kiểm tra không dùng Docker
Python 3.13, Node 24:

```sh
python -m venv .venv
# Kích hoạt .venv theo hệ điều hành
pip install -r apps/api/requirements.txt
ruff check apps/api
pytest apps/api
cd apps/web
npm ci
npm run lint
npm test
npm run build
```

CI chạy cùng các bước lint/test/build. Xem `docs/GOVERNANCE.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md` và `tasks/ONE-000.md` để biết phạm vi và quy trình review.
