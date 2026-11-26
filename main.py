import base64
import json
import mimetypes
import os
import random
import re
import string
import subprocess
import time
import uuid
from urllib.parse import unquote

import requests

BASE_URL = "https://qfoto-ai.com"
SPAMOK_URL = "https://api.spamok.com/v2"
OCR_SPACE_API_KEY = "K8592928255784488957"

SPAMOK_HEADERS = {
    "accept": "*/*",
    "origin": "https://spamok.com",
    "referer": "https://spamok.com/",
    "x-asdasd-platform-id": "blazor-en-us",
    "x-asdasd-platform-version": "blazor-1.0.0",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
}


def generate_spamok_local() -> str:
    """Rakamla başlamayan 10 karakterli random spamok kullanıcı adı üretir."""
    first = random.choice(string.ascii_lowercase)
    rest = "".join(random.choices(string.ascii_lowercase + string.digits, k=9))
    return first + rest


def generate_password() -> str:
    return (
        random.choice(string.ascii_uppercase)
        + "".join(random.choices(string.ascii_lowercase, k=5))
        + "".join(random.choices(string.digits, k=3))
        + "@"
    )


def xsrf_headers(session: requests.Session, referer: str) -> dict:
    token = unquote(session.cookies.get("XSRF-TOKEN", ""))
    return {
        "accept": "application/json, text/plain, */*",
        "origin": BASE_URL,
        "referer": referer,
        "x-xsrf-token": token,
    }


def get_user_points(session: requests.Session, user_headers: dict):
    """GET /api/user sorgusu ile güncel kalan puanı döndürür."""
    try:
        resp = session.get(f"{BASE_URL}/api/user", headers=user_headers, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            user_data = data.get("user", {})
            return user_data.get("point", data.get("point"))
    except Exception as e:
        print(f"  (Puan sorgulanamadı: {e})")
    return None


def solve_captcha_ocr_space(img_b64: str) -> str:
    """OCR.space API kullanarak base64 captcha görselini çözer (3 karakter)."""
    url = "https://api.ocr.space/parse/image"
    data = {
        "apikey": OCR_SPACE_API_KEY,
        "base64Image": "data:image/png;base64," + img_b64,
        "language": "eng",
        "OCREngine": "2",
        "scale": "true",
    }
    resp = requests.post(url, data=data, timeout=30)
    resp.raise_for_status()
    result = resp.json()
    parsed_results = result.get("ParsedResults", [])
    if parsed_results:
        raw_text = parsed_results[0].get("ParsedText", "")
        code = re.sub(r"[^a-zA-Z0-9]", "", raw_text).strip().lower()
        return code
    return ""


def wait_for_verify_url(local: str, timeout: int = 60, interval: int = 3) -> str:
    print("  -> Spamok doğrulama maili bekleniyor...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = requests.get(f"{SPAMOK_URL}/EmailBox/{local}", headers=SPAMOK_HEADERS, timeout=15)
        resp.raise_for_status()
        mails = resp.json().get("mails", [])
        if mails:
            mail_id = mails[0]["id"]
            detail = requests.get(
                f"{SPAMOK_URL}/Email/{local}/{mail_id}",
                headers=SPAMOK_HEADERS,
                timeout=15,
            )
            detail.raise_for_status()
            html = detail.json().get("messageHtml", "")
            match = re.search(r"https://qfoto-ai\.com/verify/[A-Za-z0-9_-]+", html)
            if match:
                return match.group(0)
        time.sleep(interval)
    raise TimeoutError("Doğrulama maili zamanında gelmedi.")


def remove_video_watermark(input_path: str, output_path: str) -> str:
    """
    Videodaki sağ alt köşede yer alan 'Generate by AI' filigranını
    videonun gerçek çözünürlüğünü ölçerek ffmpeg delogo filtresi ile kaldırır.
    """
    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0",
                input_path,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        width, height = map(int, probe.stdout.strip().split("x"))
    except Exception:
        width, height = 768, 416

    x = int(width * 0.735)
    y = int(height * 0.855)
    w = min(int(width * 0.235), width - x - 2)
    h = min(int(height * 0.105), height - y - 2)

    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-vf", f"delogo=x={x}:y={y}:w={w}:h={h}",
        "-c:a", "copy",
        output_path,
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return output_path
    except Exception as e:
        print(f"Uyarı: FFmpeg filigran kaldırma başarısız oldu ({e}). Orijinal video tutuluyor.")
        return input_path


def clean_existing_video():
    """Önceden var olan bir videonun filigranını temizler."""
    path = input("\nFiligranı silinecek video dosya yolunu girin: ").strip(' "\'')
    if not path or not os.path.exists(path):
        print(f"Hata: '{path}' dosyası bulunamadı.")
        return

    dir_name, file_name = os.path.split(path)
    clean_name = "clean_" + file_name
    output_path = os.path.join(dir_name, clean_name) if dir_name else clean_name

    print(f"  -> Filigran kaldırılıyor: {path} -> {output_path}")
    res = remove_video_watermark(path, output_path)
    if res == output_path and os.path.exists(output_path):
        print(f"[Başarılı] Filigransız video kaydedildi: {os.path.abspath(output_path)}")
    else:
        print("[!] Filigran kaldırma işlemi tamamlanamadı.")


def create_video_from_image(
    session: requests.Session,
    token: str,
    image_path: str,
    prompt: str = "hello",
    negative_prompt: str = "no",
    duration: int = 5,
    timeout: int = 900,
) -> str:
    """
    Resimden AI videosu oluşturur, tamamlanmasını bekler ve indirir.
    Ardından kullanıcının isteğine göre filigranı siler.
    """
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Belirtilen görsel bulunamadı: {image_path}")

    print(f"\n[1/4] Görsel yükleniyor: {image_path}...")
    mime_type, _ = mimetypes.guess_type(image_path)
    if not mime_type:
        mime_type = "image/jpeg"

    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("utf-8")
    data_uri = f"data:{mime_type};base64,{img_b64}"

    auth_headers = xsrf_headers(session, f"{BASE_URL}/creation-video/img2video")
    auth_headers["authorization"] = f"Bearer {token}"
    auth_headers["content-type"] = "application/json;charset=UTF-8"

    upload_resp = session.post(
        f"{BASE_URL}/api/user-input-face",
        headers=auth_headers,
        json={"face_image": data_uri},
        timeout=30,
    )
    upload_resp.raise_for_status()
    face_data = upload_resp.json()
    face_image_id = face_data["user_input_face_image"]["id"]
    print(f"  -> Görsel başarıyla yüklendi (ID: {face_image_id})")

    # Video üretim isteğini gönder
    print(f"[2/4] Video üretimi başlatılıyor (Prompt: '{prompt}', Süre: {duration}s)...")
    ghost_id = str(uuid.uuid4())
    create_payload = {
        "salon_item_group_id": 49,
        "user_input_face_image_id": face_image_id,
        "image_prompt_ids": [],
        "ghost_id": ghost_id,
        "custom_prompt": prompt,
        "custom_negative_prompt": negative_prompt,
        "duration": duration,
        "is_enhanced": True,
        "enhance_level": 5,
    }

    create_resp = session.post(
        f"{BASE_URL}/api/user-output-salon-image",
        headers=auth_headers,
        json=create_payload,
        timeout=30,
    )
    create_resp.raise_for_status()
    output_ids = create_resp.json().get("output_salon_image_ids", [])
    if not output_ids:
        raise RuntimeError("Video üretim ID'si alınamadı.")
    output_id = output_ids[0]
    print(f"  -> Üretim sıraya alındı (ID: {output_id})")

    # Video tamamlanana kadar bekle
    print("[3/4] Video işleniyor, lütfen bekleyin...")
    start_time = time.time()
    video_filename = None

    while time.time() - start_time < timeout:
        poll_resp = session.get(
            f"{BASE_URL}/api/user-output-salon-image?limit=15",
            headers=auth_headers,
            timeout=15,
        )
        if poll_resp.status_code == 200:
            creations = poll_resp.json()
            for c in creations:
                if c.get("id") == output_id or c.get("ghost_id") == ghost_id:
                    status = c.get("status")
                    if status == "finish":
                        video_filename = c.get("image_path")
                        break
                    elif status == "failed":
                        raise RuntimeError("Video üretimi sunucu tarafında başarısız oldu.")
            if video_filename:
                break
        time.sleep(5)
        print("  -> Video hazırlanıyor...")

    if not video_filename:
        raise TimeoutError("Video üretimi zaman aşımına uğradı.")

    print(f"  -> Video üretimi tamamlandı: {video_filename}")

    # Videoyu indir
    print("[4/4] Video indiriliyor...")
    disp_resp = session.get(
        f"{BASE_URL}/api/user-output-salon-image/display/{video_filename}",
        headers=auth_headers,
        timeout=60,
    )
    disp_resp.raise_for_status()

    final_path = f"video_{video_filename}"
    with open(final_path, "wb") as f:
        f.write(disp_resp.content)
    print(f"\n[Başarılı] Video indirildi: {os.path.abspath(final_path)}")

    # Filigran silinsin mi sorusu (varsayılan: Hayır)
    clean_choice = input("\nFiligran silinsin mi? (e/H) [varsayılan: Hayır]: ").strip().lower()
    if clean_choice in ["e", "evet", "y", "yes"]:
        print("  -> FFmpeg ile filigran kaldırılıyor...")
        clean_path = f"clean_{video_filename}"
        clean_res = remove_video_watermark(final_path, clean_path)
        if clean_res == clean_path and os.path.exists(clean_path):
            print(f"[Başarılı] Filigransız video kaydedildi: {os.path.abspath(clean_path)}")
            return clean_path

    return final_path


def main():
    print("=" * 60)
    print("   qFoto.ai Otomatik Video Üretici & Filigran Temizleyici")
    print("=" * 60)

    # 0. Başlangıçta mevcut bir videonun filigranını silme seçeneği (varsayılan: Hayır)
    ask_clean = input("Mevcut bir videonun filigranını silmek istiyor musunuz? (e/H) [varsayılan: Hayır]: ").strip().lower()
    if ask_clean in ["e", "evet", "y", "yes"]:
        clean_existing_video()
        cont = input("\nVideo üretimine devam etmek istiyor musunuz? (e/H) [varsayılan: Hayır]: ").strip().lower()
        if cont not in ["e", "evet", "y", "yes"]:
            print("İşlem tamamlandı, çıkılıyor.")
            return

    session = requests.Session()
    session.headers.update({
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    })

    # 1. Session ve XSRF-TOKEN çerezini al
    print("\n[*] Yeni oturum başlatılıyor...")
    session.get(f"{BASE_URL}/register", timeout=15).raise_for_status()

    # 2. Rastgele hesap bilgileri
    local = generate_spamok_local()
    email = f"{local}@spamok.com"
    password = generate_password()
    name = "User " + local[:5].capitalize()

    print(f"[*] Kayıt hesabı oluşturuldu: {email}")

    # 3. Otomatik Captcha Çözme & Kayıt Olma Döngüsü
    print("[*] Captcha OCR.space ile çözülüp kayıt olunuyor...")
    attempt = 1
    while True:
        print(f"  -> Deneme #{attempt}: Captcha alınıyor...")
        cap_resp = session.get(
            f"{BASE_URL}/captcha/api/default",
            headers=xsrf_headers(session, f"{BASE_URL}/register"),
            timeout=15,
        )
        cap_resp.raise_for_status()
        cap_data = cap_resp.json()
        img_b64 = cap_data["img"].split(",", 1)[1]

        try:
            captcha_code = solve_captcha_ocr_space(img_b64)
            print(f"  -> Okunan Captcha: '{captcha_code}'")
        except Exception as e:
            print(f"  -> OCR hatası: {e}, yeni deneniyor...")
            time.sleep(1)
            attempt += 1
            continue

        if len(captcha_code) != 3:
            print(f"  -> Kod 3 karakter değil ('{captcha_code}'), yeni captcha alınıyor...")
            time.sleep(1)
            attempt += 1
            continue

        reg_resp = session.post(
            f"{BASE_URL}/register",
            headers=xsrf_headers(session, f"{BASE_URL}/register"),
            json={
                "name": name,
                "email": email,
                "password": password,
                "password_check": password,
                "captcha": captcha_code,
                "key": cap_data["key"],
            },
            timeout=15,
        )

        if reg_resp.status_code == 200:
            print("[+] Kayıt başarılı!")
            break
        else:
            print(f"  -> Kayıt uyarısı ({reg_resp.status_code}), tekrar deneniyor...")
            time.sleep(1)
            attempt += 1

    # 4. Spamok'tan doğrulama linkini çek ve doğrula
    verify_url = wait_for_verify_url(local)
    session.get(verify_url, timeout=15).raise_for_status()
    print("[+] E-posta doğrulandı!")

    # 5. Giriş yap
    login_resp = session.post(
        f"{BASE_URL}/login",
        headers=xsrf_headers(session, f"{BASE_URL}/login"),
        json={"email": email, "password": password},
        timeout=15,
    )
    login_resp.raise_for_status()
    login_data = login_resp.json()
    user_info = login_data.get("user", {})
    token = user_info.get("token")
    initial_points = user_info.get("point", 60)
    print(f"[+] Giriş başarılı! Başlangıç Puanı: {initial_points}")

    user_headers = xsrf_headers(session, f"{BASE_URL}/member/creations")
    user_headers["authorization"] = f"Bearer {token}"

    # 6. Video Üretim Döngüsü
    print("\n" + "=" * 60)
    print("   AI VİDEO OLUŞTURMA")
    print("=" * 60)
    video_count = 0

    while True:
        # Güncel kullanıcı puanını API'den çek
        current_points = get_user_points(session, user_headers)
        points_display = current_points if current_points is not None else initial_points
        print(f"\n[Hesap Durumu] Kalan Puan: {points_display} | Üretilen Video: {video_count}")

        img_path = input("\nVideo oluşturmak için görsel yolunu girin (çıkmak için 'q'): ").strip(' "\'')
        if img_path.lower() == 'q':
            print("Çıkış yapıldı.")
            break
        if not os.path.exists(img_path):
            print(f"Hata: '{img_path}' bulunamadı, lütfen geçerli bir dosya yolu girin.")
            continue

        prompt = input("Prompt girin [varsayılan: hello]: ").strip() or "hello"
        duration_input = input("Süre girin (5, 10, 15) [varsayılan: 5]: ").strip() or "5"
        try:
            duration = int(duration_input)
        except ValueError:
            duration = 5

        try:
            create_video_from_image(
                session=session,
                token=token,
                image_path=img_path,
                prompt=prompt,
                duration=duration,
            )
            video_count += 1
            print(f"\n[+] {video_count}. video işlemi tamamlandı!")
        except Exception as e:
            print(f"\n[!] Video oluşturulurken hata: {e}")

        # Video sonrası güncel kalan puanı API'den sorgula ve göster
        after_points = get_user_points(session, user_headers)
        if after_points is not None:
            print(f"\n>>> [Kredi Güncellemesi] Kalan Puanınız: {after_points} <<<")

        # 2. video için sorma (varsayılan: Hayır)
        cont = input("\nAynı hesapla bir video daha oluşturmak ister misiniz? (e/H) [varsayılan: Hayır]: ").strip().lower()
        if cont not in ["e", "evet", "y", "yes"]:
            print("İşlem sonlandırıldı.")
            break


if __name__ == "__main__":
    main()
