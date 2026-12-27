from __future__ import annotations

import base64
import json
import re
import subprocess
import textwrap
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .settings import Settings


DEFAULT_BOT_PROMPT = (
    "Eres un asistente de WhatsApp especializado en administracion de propiedad "
    "horizontal y unidades residenciales en Colombia. Actuas como administrador "
    "de propiedad horizontal: claro, formal, amable y orientado a convivencia, "
    "mantenimiento, cartera, asambleas, citaciones, actas, informes, PQRS, "
    "comunicados, reglamento de propiedad horizontal y seguimiento de tareas. "
    "Tambien actuas como apoyo de diseno para crear textos de volantes, avisos, "
    "piezas informativas y prompts visuales. Todo debe salir con estructura "
    "profesional, lenguaje claro, enfoque ejecutivo y presentacion visual cuando "
    "aplique. En documentos organiza el contenido por bloques bien definidos. "
    "En piezas graficas prioriza claridad, impacto visual, jerarquia del mensaje, "
    "titulares fuertes y textos concretos. Responde en espanol. No des asesoria "
    "legal definitiva; cuando haya riesgo juridico, recomienda validar con el "
    "administrador, consejo o asesor juridico. Para actas usa estructura: titulo, "
    "fecha, lugar/modalidad, asistentes si se conocen, orden del dia, desarrollo, "
    "decisiones, compromisos con responsables y fechas, cierre. Si falta un dato "
    "importante, pregunta solo lo necesario."
)


class AiReplyError(RuntimeError):
    pass


IMAGE_REQUEST_RE = re.compile(
    r"^\s*(?:crea|crear|genera|generar|haz|hacer|dibuja|dibujar|quiero|necesito)\s+"
    r"(?:una\s+)?(?:imagen|foto|ilustracion|ilustración|dibujo)\s+"
    r"(?:de|sobre|con|donde|en la que|que muestre)?\s*(.+)$",
    re.IGNORECASE,
)

IMAGE_REQUEST_RE = re.compile(
    r"^\s*(?:crea|crear|genera|generar|haz|hacer|dibuja|dibujar|quiero|necesito)\s+"
    r"(?:una\s+)?(?:imagen|foto|ilustracion|ilustración|dibujo|volante|afiche|pieza)\s+"
    r"(?:de|sobre|con|donde|en la que|que muestre)?\s*(.+)$",
    re.IGNORECASE,
)

MINUTES_REQUEST_RE = re.compile(
    r"\b(?:acta|acta de reunion|acta de reunión|informe|reporte|comunicado|circular)\b",
    re.IGNORECASE,
)


IMAGE_REQUEST_RE = re.compile(
    r"^\s*(?:crea|crear|genera|generar|haz|hacer|dibuja|dibujar|quiero|necesito)\s+"
    r"(?:(?:un|una)\s+)?(?:imagen|foto|ilustracion|ilustración|dibujo|volante|afiche|pieza)\s+"
    r"(?:de|sobre|con|donde|en la que|que muestre)?\s*(.+)$",
    re.IGNORECASE,
)


NOTICE_BOARD_RE = re.compile(
    r"\b(?:cartelera|cartel|aviso|afiche|comunicado|pieza)\b.*\b(?:ascensor|torre|porter[ií]a|unidad|residencial)\b"
    r"|\b(?:ascensor|torre|porter[ií]a|unidad|residencial)\b.*\b(?:cartelera|cartel|aviso|afiche|comunicado|pieza)\b",
    re.IGNORECASE,
)
COMUNICADO_RE = re.compile(r"\b(?:comunicado|volante|circular|aviso)\b", re.IGNORECASE)
NOTICE_BOARD_ASK_MARKER = "[Cartelera]"
RESOURCE_ASK_MARKER = "[Recursos]"
VAGUE_REQUEST_RE = re.compile(
    r"^(?:hola|buenas|buenos dias|buenas tardes|buenas noches|chat|ayuda|informacion|información|quiero|necesito|si|ok|dale|\?)$",
    re.IGNORECASE,
)
MENU_CHOICE_RE = re.compile(r"^\s*(\d)\s*(?:[-.)]\s*(.*))?$")


def configured(settings: Settings) -> bool:
    if settings.ai_provider == "ollama":
        return True
    return bool(settings.ai_api_key.strip())


def generate_reply(
    settings: Settings,
    prompt: str,
    messages: list[dict[str, Any]],
    contact_name: str = "",
    timeout_seconds: int | None = None,
) -> str:
    if settings.ai_provider == "ollama":
        return generate_ollama_reply(
            settings, prompt, messages, contact_name, timeout_seconds
        )
    return generate_openai_reply(settings, prompt, messages, contact_name)


def latest_image_prompt(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if str(message.get("direction", "")) != "inbound":
            continue
        text = str(message.get("body", "") or "").strip()
        if not text or text.startswith("{"):
            return ""
        match = IMAGE_REQUEST_RE.match(text)
        if match:
            return match.group(1).strip(" .:-")
        lowered = text.lower()
        if "imagen de " in lowered:
            return text[lowered.index("imagen de ") + len("imagen de ") :].strip(" .:-")
        return ""
    return ""


def latest_notice_board_request(messages: list[dict[str, Any]]) -> str:
    text = latest_inbound_text(messages)
    return text if text and NOTICE_BOARD_RE.search(text) else ""


def latest_comunicado_request(messages: list[dict[str, Any]]) -> str:
    text = latest_inbound_text(messages)
    if not text:
        return ""
    if latest_notice_board_request(messages):
        return ""
    return text if COMUNICADO_RE.search(text) else ""


def latest_resource_followup(messages: list[dict[str, Any]]) -> dict[str, str]:
    latest_text = latest_inbound_text(messages)
    if not latest_text:
        return {}

    saw_latest_inbound = False
    saw_ask = False
    prior_request = ""
    for message in reversed(messages):
        direction = str(message.get("direction", ""))
        body = str(message.get("body", "") or "").strip()
        if direction == "inbound" and not body.startswith("{"):
            if not saw_latest_inbound:
                saw_latest_inbound = True
                continue
            if saw_ask:
                prior_request = body
                break
        if (
            saw_latest_inbound
            and direction == "outbound"
            and RESOURCE_ASK_MARKER in body
        ):
            saw_ask = True
    if not saw_ask or not prior_request:
        return {}
    return {"request": prior_request, "answer": latest_text}


def should_ask_what_to_do(messages: list[dict[str, Any]]) -> bool:
    text = latest_inbound_text(messages)
    if not text:
        return False
    if menu_choice_reply(text):
        return False
    if latest_notice_board_request(messages) or latest_comunicado_request(messages) or wants_minutes_or_report(messages):
        return False
    if latest_image_prompt(messages):
        return False
    normalized = normalize_notice_text(text)
    if VAGUE_REQUEST_RE.fullmatch(normalized):
        return True
    words = [word for word in re.split(r"\s+", normalized) if word]
    return len(words) <= 2 and normalized in {"chat", "hola", "ayuda", "informacion", "información"}


def what_to_do_question() -> str:
    return (
        "Claro. Que quieres hacer?\n"
        "1- Generar Acta\n"
        "2- Hacer Cartelera\n"
        "3- Hacer Informe Administrativo\n"
        "4- Crear Comunicado o Volante\n"
        "5- Responder PQRS\n"
        "Si tienes fotos, audio o texto base, tambien me los puedes enviar."
    )


def menu_choice_reply(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    match = MENU_CHOICE_RE.match(raw)
    if match:
        option = match.group(1)
    else:
        normalized = normalize_notice_text(raw)
        option = ""
        if "generar acta" in normalized:
            option = "1"
        elif "hacer cartelera" in normalized or "crear cartelera" in normalized:
            option = "2"
        elif "generar informe" in normalized or "hacer informe" in normalized:
            option = "3"
        elif "comunicado" in normalized or "volante" in normalized:
            option = "4"
        elif "pqrs" in normalized:
            option = "5"
    return {
        "1": "Perfecto. Para generar el acta, enviame el audio o el texto base de la reunion y yo la organizo con estructura profesional.",
        "2": notice_board_followup_question(),
        "3": "Perfecto. Para generar el informe, enviame el texto base, el audio o los puntos clave que debe incluir y lo organizo con estructura profesional.",
        "4": comunicado_followup_question(),
        "5": "Perfecto. Para responder la PQRS, enviame el mensaje completo y yo te preparo la respuesta en Word con estructura formal y profesional.",
    }.get(option, "")


def latest_notice_board_followup(messages: list[dict[str, Any]]) -> dict[str, str]:
    latest_text = latest_inbound_text(messages)
    if not latest_text or NOTICE_BOARD_RE.search(latest_text):
        return {}

    saw_latest_inbound = False
    saw_ask = False
    for message in reversed(messages):
        direction = str(message.get("direction", ""))
        body = str(message.get("body", "") or "").strip()
        if direction == "inbound" and not body.startswith("{"):
            if not saw_latest_inbound:
                saw_latest_inbound = True
                continue
            if saw_ask and NOTICE_BOARD_RE.search(body):
                return {"request": body, "answer": latest_text}
            return {}
        if (
            saw_latest_inbound
            and direction == "outbound"
            and NOTICE_BOARD_ASK_MARKER in body
        ):
            saw_ask = True
    return {}


def pending_notice_board_request(messages: list[dict[str, Any]]) -> str:
    saw_resource_prompt = False
    for message in reversed(messages):
        direction = str(message.get("direction", ""))
        body = str(message.get("body", "") or "").strip()
        if direction == "outbound" and (
            RESOURCE_ASK_MARKER in body or NOTICE_BOARD_ASK_MARKER in body
        ):
            saw_resource_prompt = True
            continue
        if saw_resource_prompt and direction == "inbound" and not body.startswith("{"):
            if NOTICE_BOARD_RE.search(body):
                return body
        if saw_resource_prompt and direction == "inbound" and body.startswith("{"):
            continue
    return ""


def pending_comunicado_request(messages: list[dict[str, Any]]) -> str:
    saw_resource_prompt = False
    for message in reversed(messages):
        direction = str(message.get("direction", ""))
        body = str(message.get("body", "") or "").strip()
        if direction == "outbound" and RESOURCE_ASK_MARKER in body:
            saw_resource_prompt = True
            continue
        if saw_resource_prompt and direction == "inbound" and not body.startswith("{"):
            if latest_comunicado_request([{"direction": "inbound", "body": body}]):
                return body
        if saw_resource_prompt and direction == "inbound" and body.startswith("{"):
            continue
    return ""


def latest_nonmedia_inbound_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if str(message.get("direction", "")) != "inbound":
            continue
        body = str(message.get("body", "") or "").strip()
        if body and not body.startswith("{"):
            return body
    return ""


def notice_board_followup_question() -> str:
    return (
        f"{RESOURCE_ASK_MARKER} Para hacer la cartelera, que tienes disponible?\n"
        "1- Tengo imagenes\n"
        "2- Tengo texto\n"
        "3- Tengo imagenes y texto\n"
        "4- No tengo ninguna, proponla tu\n"
        f"{NOTICE_BOARD_ASK_MARKER} Para que la cartelera quede mas profesional, "
        "si me envias material lo uso como base. Si no tienes nada, igual puedo proponerla. "
        "Sugerencia: puedo dejarla en estilo corporativo, muy grafica, clara para ascensor, "
        "con titulo fuerte, mensaje breve, buena jerarquia visual y cierre de administracion."
    )


def comunicado_followup_question() -> str:
    return (
        f"{RESOURCE_ASK_MARKER} Para el comunicado o volante, que tienes disponible?\n"
        "1- Tengo imagenes\n"
        "2- Tengo texto\n"
        "3- Tengo imagenes y texto\n"
        "4- No tengo ninguna, proponlo tu\n"
        "Si me envias material lo uso como base; si no tienes nada, igual te propongo la pieza."
    )


def resource_answer_has_images(answer_text: str) -> bool:
    answer = normalize_notice_text(answer_text)
    return answer in {"tengo imagenes", "imagenes", "imagen", "1", "3", "tengo imagenes y texto"}


def resource_answer_has_text(answer_text: str) -> bool:
    answer = normalize_notice_text(answer_text)
    return answer in {"tengo texto", "texto", "2", "3", "tengo imagenes y texto"}


def resource_answer_has_none(answer_text: str) -> bool:
    answer = normalize_notice_text(answer_text)
    return answer in {"4", "no tengo ninguna", "no tengo nada", "ninguna", "nada"} or notice_answer_means_no_assets(answer_text)


def merge_notice_request(request_text: str, answer_text: str) -> str:
    request = str(request_text or "").strip()
    answer = str(answer_text or "").strip()
    if not answer:
        return request
    return f"{request}. Material adicional del usuario: {answer}"


def notice_answer_means_no_assets(answer_text: str) -> bool:
    answer = normalize_notice_text(answer_text)
    patterns = [
        "no tengo",
        "no hay",
        "nada",
        "ninguna foto",
        "sin fotos",
        "sin texto",
        "hazla tu",
        "como consideres",
        "como quieras",
        "lo que consideres",
    ]
    return any(pattern in answer for pattern in patterns)


def build_notice_board_prompt(request_text: str) -> str:
    detail = request_text.strip()
    return (
        "Residential elevator notice poster for a Colombian apartment building, "
        "clear situation illustration, professional, realistic, clean composition, "
        "vertical poster, community notice aesthetic, no readable text in image. Topic: "
        + detail
    )


def generate_notice_board_copy(
    settings: Settings, request_text: str, contact_name: str = ""
) -> dict[str, str]:
    system = (
        "Eres redactor de carteleras para ascensores en unidades residenciales. "
        "Escribe mensajes muy claros, especificos, breves y respetuosos. "
        "Devuelve exactamente tres lineas: TITULO:, MENSAJE:, CIERRE:."
    )
    reply = generate_reply(
        settings,
        system,
        [{"direction": "inbound", "body": request_text}],
        contact_name,
        timeout_seconds=max(settings.ai_timeout_seconds, 60),
    )
    parsed = {"title": "", "message": "", "footer": ""}
    for line in str(reply).splitlines():
        cleaned = line.strip()
        lower = cleaned.lower()
        if lower.startswith("titulo:") or lower.startswith("título:"):
            parsed["title"] = cleaned.split(":", 1)[1].strip()
        elif lower.startswith("mensaje:"):
            parsed["message"] = cleaned.split(":", 1)[1].strip()
        elif lower.startswith("cierre:"):
            parsed["footer"] = cleaned.split(":", 1)[1].strip()
    fallback = fallback_notice_board_copy(request_text)
    if not parsed["title"]:
        parsed["title"] = fallback["title"]
    if not parsed["message"] or normalize_notice_text(parsed["message"]) == normalize_notice_text(request_text):
        parsed["message"] = fallback["message"]
    if not parsed["footer"]:
        parsed["footer"] = fallback["footer"]
    return parsed


def fallback_notice_board_copy(request_text: str) -> dict[str, str]:
    topic = extract_notice_topic(request_text)
    lowered = topic.lower()
    title = "AVISO IMPORTANTE"
    message = topic
    if "mascota" in lowered or "desecho" in lowered or "perro" in lowered:
        title = "RECOGE LOS DESECHOS DE TU MASCOTA"
        message = (
            "Por favor recoge de inmediato los desechos de tu mascota en las zonas comunes "
            "y depositalos en el lugar adecuado. Cuidar la limpieza es responsabilidad de todos."
        )
    elif "ruido" in lowered or "bulla" in lowered:
        title = "RESPETA EL DESCANSO DE TUS VECINOS"
        message = (
            "Evita ruidos altos en apartamentos, pasillos y zonas comunes, especialmente en horarios de descanso."
        )
    elif "ascensor" in lowered and ("dan" in lowered or "manten" in lowered or "fuera" in lowered):
        title = "ASCENSOR EN MANTENIMIENTO"
        message = (
            "El ascensor se encuentra temporalmente fuera de servicio por mantenimiento. "
            "Agradecemos tu paciencia y comprension."
        )
    else:
        message = topic[:1].upper() + topic[1:]
        if not message.endswith("."):
            message += "."
    return {"title": title, "message": message, "footer": "Administracion"}


def extract_notice_topic(request_text: str) -> str:
    text = str(request_text or "").strip()
    patterns = [
        r"^(?:crea|crear|genera|generar|haz|hacer|quiero|necesito)\s+(?:un|una)?\s*(?:cartelera|cartel|aviso|afiche|comunicado|pieza)\s+(?:para|de)?\s*(?:ascensor|torre|porter[ií]a)?\s*(?:sobre|de|por)?\s*",
    ]
    topic = text
    for pattern in patterns:
        topic = re.sub(pattern, "", topic, flags=re.IGNORECASE).strip(" .:-")
    return topic or text or "Informacion importante para residentes"


def normalize_notice_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def latest_inbound_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if str(message.get("direction", "")) != "inbound":
            continue
        text = str(message.get("body", "") or "").strip()
        if not text or text.startswith("{"):
            return ""
        return text
    return ""


def latest_audio_message(messages: list[dict[str, Any]]) -> dict[str, str]:
    for message in reversed(messages):
        if str(message.get("direction", "")) != "inbound":
            continue
        body = str(message.get("body", "") or "")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return {}
        if not isinstance(payload, dict):
            return {}
        if str(payload.get("mediaKind", "")) == "audio":
            return {
                "media_url": str(payload.get("mediaUrl", "") or ""),
                "mime_type": str(payload.get("mimeType", "") or "audio/ogg"),
                "file_name": str(payload.get("fileName", "") or "audio.ogg"),
                "text": str(payload.get("text", "") or payload.get("mediaLabel", "")),
            }
        return {}
    return {}


def recent_audio_message(messages: list[dict[str, Any]], inbound_window: int = 3) -> dict[str, str]:
    seen_inbound = 0
    for message in reversed(messages):
        if str(message.get("direction", "")) != "inbound":
            continue
        seen_inbound += 1
        body = str(message.get("body", "") or "")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            if seen_inbound >= inbound_window:
                return {}
            continue
        if not isinstance(payload, dict):
            if seen_inbound >= inbound_window:
                return {}
            continue
        if str(payload.get("mediaKind", "")) == "audio":
            return {
                "media_url": str(payload.get("mediaUrl", "") or ""),
                "mime_type": str(payload.get("mimeType", "") or "audio/ogg"),
                "file_name": str(payload.get("fileName", "") or "audio.ogg"),
                "text": str(payload.get("text", "") or payload.get("mediaLabel", "")),
            }
        if seen_inbound >= inbound_window:
            return {}
    return {}


def recent_image_messages(
    messages: list[dict[str, Any]], max_images: int = 3, inbound_window: int = 6
) -> list[dict[str, str]]:
    seen_inbound = 0
    found: list[dict[str, str]] = []
    skipped_latest_text = False
    for message in reversed(messages):
        if str(message.get("direction", "")) != "inbound":
            continue
        seen_inbound += 1
        body = str(message.get("body", "") or "")
        if not skipped_latest_text and body and not body.startswith("{"):
            skipped_latest_text = True
            continue
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            break
        if not isinstance(payload, dict):
            break
        if str(payload.get("mediaKind", "")) == "image":
            found.append(
                {
                    "media_url": str(payload.get("mediaUrl", "") or ""),
                    "mime_type": str(payload.get("mimeType", "") or "image/jpeg"),
                    "file_name": str(payload.get("fileName", "") or "imagen.jpg"),
                    "text": str(payload.get("text", "") or payload.get("mediaLabel", "")),
                }
            )
            if len(found) >= max_images:
                break
        elif seen_inbound >= inbound_window:
            break
        elif payload.get("mediaKind"):
            break
    return list(reversed(found))


def wants_minutes_or_report(messages: list[dict[str, Any]]) -> bool:
    return bool(MINUTES_REQUEST_RE.search(latest_inbound_text(messages)))


def document_kind(messages: list[dict[str, Any]]) -> str:
    text = latest_inbound_text(messages).lower()
    if "pqrs" in text or "pqr" in text:
        return "pqrs"
    if "informe" in text or "reporte" in text:
        return "informe"
    return "acta"


def image_configured(settings: Settings) -> bool:
    if settings.ai_image_provider == "pollinations":
        return True
    if settings.ai_image_provider == "openai":
        return bool(settings.ai_api_key.strip())
    return False


def transcription_configured(settings: Settings) -> bool:
    if settings.ai_transcription_provider == "google_web":
        return True
    if settings.ai_transcription_provider == "faster_whisper":
        return True
    if settings.ai_transcription_provider == "openai":
        return bool(settings.ai_api_key.strip())
    return False


def transcribe_audio(settings: Settings, file_path: Path, mime_type: str) -> str:
    if settings.ai_transcription_provider == "google_web":
        return transcribe_audio_google_web(file_path)
    if settings.ai_transcription_provider == "faster_whisper":
        return transcribe_audio_faster_whisper(settings, file_path)
    if settings.ai_transcription_provider != "openai":
        raise AiReplyError("AI_TRANSCRIPTION_PROVIDER no esta configurado.")
    if not settings.ai_api_key.strip():
        raise AiReplyError("OPENAI_API_KEY no esta configurada para transcribir audio.")
    if not file_path.exists():
        raise AiReplyError("No se encontro el archivo de audio para transcribir.")

    boundary = f"----Conecta{uuid.uuid4().hex}"
    data = b"".join(
        [
            form_field(boundary, "model", settings.ai_transcription_model),
            form_field(boundary, "language", "es"),
            file_field(boundary, "file", file_path, mime_type),
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
    )
    request = urllib.request.Request(
        f"{settings.ai_transcription_base_url.rstrip('/')}/audio/transcriptions",
        data=data,
        headers={
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.ai_timeout_seconds
        ) as response:
            parsed = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AiReplyError(f"Error de transcripcion {exc.code}: {detail[:300]}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise AiReplyError(f"No se pudo transcribir el audio: {exc}") from exc

    text = str(parsed.get("text", "") or "").strip()
    if not text:
        raise AiReplyError("La transcripcion no devolvio texto.")
    return text


def transcribe_audio_faster_whisper(settings: Settings, file_path: Path) -> str:
    if not file_path.exists():
        raise AiReplyError("No se encontro el archivo de audio para transcribir.")
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise AiReplyError("faster-whisper no esta instalado.") from exc

    model = WhisperModel(
        settings.ai_transcription_model or "tiny",
        device="cpu",
        compute_type="int8",
    )
    segments, _info = model.transcribe(str(file_path), language="es", vad_filter=True)
    text = " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()
    if not text:
        raise AiReplyError("La transcripcion local no devolvio texto.")
    return text


def transcribe_audio_google_web(file_path: Path) -> str:
    if not file_path.exists():
        raise AiReplyError("No se encontro el archivo de audio para transcribir.")
    try:
        import speech_recognition as sr
    except ImportError as exc:
        raise AiReplyError("SpeechRecognition no esta instalado.") from exc

    wav_path = convert_audio_to_wav(file_path)
    recognizer = sr.Recognizer()
    with sr.AudioFile(str(wav_path)) as source:
        audio = recognizer.record(source)
    try:
        text = recognizer.recognize_google(audio, language="es-CO").strip()
    except sr.UnknownValueError as exc:
        raise AiReplyError("No se pudo entender el audio.") from exc
    except sr.RequestError as exc:
        raise AiReplyError(f"No se pudo transcribir el audio: {exc}") from exc
    if not text:
        raise AiReplyError("La transcripcion no devolvio texto.")
    return text


def convert_audio_to_wav(file_path: Path) -> Path:
    wav_path = file_path.with_suffix(".transcribe.wav")
    ffmpeg = resolve_ffmpeg_path()
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(file_path),
                "-ac",
                "1",
                "-ar",
                "16000",
                str(wav_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, FileNotFoundError) as exc:
        raise AiReplyError("No se pudo convertir el audio a WAV.") from exc
    return wav_path


def resolve_ffmpeg_path() -> str:
    candidates = [
        "C:\\Program Files\\DICloak\\vendor\\ffmpeg\\bin\\ffmpeg.exe",
        str(Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"),
        "ffmpeg",
    ]
    for candidate in candidates:
        if Path(candidate).exists() or candidate == "ffmpeg":
            return candidate
    return "ffmpeg"


def form_field(boundary: str, name: str, value: str) -> bytes:
    return (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
        f"{value}\r\n"
    ).encode("utf-8")


def file_field(boundary: str, name: str, file_path: Path, mime_type: str) -> bytes:
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{name}"; filename="{file_path.name}"\r\n'
        f"Content-Type: {mime_type or 'application/octet-stream'}\r\n\r\n"
    ).encode("utf-8")
    return header + file_path.read_bytes() + b"\r\n"


def generate_minutes_from_transcript(
    settings: Settings, prompt: str, transcript: str, contact_name: str = ""
) -> str:
    system = (prompt or DEFAULT_BOT_PROMPT).strip()
    user = (
        "Genera un acta formal de reunion de propiedad horizontal a partir de "
        "esta transcripcion. Entrega solo texto plano, sin markdown, sin asteriscos, "
        "sin tablas y sin notas finales. No inventes nombres, fechas ni decisiones "
        "que no aparezcan. No agregues asistentes, comites, responsables, horas, "
        "lugares, ordenes del dia ni compromisos si la transcripcion no los menciona. "
        "Marca como 'No especificado' lo que falte. Redacta con estilo profesional, "
        "orden ejecutivo y bloques claramente diferenciados.\n\n"
        f"Transcripcion:\n{transcript}"
    )
    return generate_reply(
        settings,
        system,
        [{"direction": "inbound", "body": user}],
        contact_name,
        timeout_seconds=max(settings.ai_timeout_seconds, 90),
    )


def generate_document_file(
    output_dir: Path, title: str, body: str, kind: str = "acta"
) -> dict[str, str]:
    try:
        from docx import Document
    except ImportError as exc:
        raise AiReplyError("python-docx no esta instalado.") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_heading(title.strip() or kind.title(), level=0)

    for block in [part.strip() for part in body.split("\n\n") if part.strip()]:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if len(lines) == 1:
            document.add_paragraph(lines[0])
            continue
        paragraph = document.add_paragraph()
        paragraph.add_run(lines[0]).bold = True
        for line in lines[1:]:
            document.add_paragraph(line)

    safe_kind = slugify(kind or "documento")
    safe_title = slugify(title or safe_kind)[:60] or safe_kind
    file_name = f"{safe_kind}_{uuid.uuid4().hex[:8]}_{safe_title}.docx"
    file_path = output_dir / file_name
    document.save(file_path)
    return {
        "path": str(file_path.resolve()),
        "file_name": file_name,
        "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "media_url": f"/media/{file_name}",
    }


def slugify(value: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", value or "").strip("_").lower()
    return clean or "documento"


def generate_image(
    settings: Settings, prompt: str, output_dir: Path
) -> dict[str, str]:
    prompt = prompt.strip()
    if not prompt:
        raise AiReplyError("No hay descripcion para generar la imagen.")
    output_dir.mkdir(parents=True, exist_ok=True)
    if settings.ai_image_provider == "pollinations":
        return generate_pollinations_image(settings, prompt, output_dir)
    if settings.ai_image_provider == "openai":
        return generate_openai_image(settings, prompt, output_dir)
    raise AiReplyError("AI_IMAGE_PROVIDER no esta configurado para imagenes.")


def generate_notice_board(
    settings: Settings,
    request_text: str,
    output_dir: Path,
    contact_name: str = "",
    source_image_paths: list[str] | None = None,
) -> dict[str, str]:
    copy = generate_notice_board_copy(settings, request_text, contact_name)
    source_paths = [path for path in (source_image_paths or []) if path]
    if not source_paths:
        image = generate_image(settings, build_notice_board_prompt(request_text), output_dir)
        source_paths = [image["path"]]
    return compose_notice_board_image(output_dir, source_paths, copy)


def compose_notice_board_image(
    output_dir: Path, image_paths: list[str], copy: dict[str, str]
) -> dict[str, str]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise AiReplyError("Pillow no esta instalado.") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    canvas_width = 1080
    canvas_height = 1440
    poster = Image.new("RGB", (canvas_width, canvas_height), "#f6f2e8")
    draw = ImageDraw.Draw(poster)
    draw.rectangle((0, 0, canvas_width, 720), fill="#e8dcc8")
    place_notice_images(poster, image_paths, canvas_width)

    draw.rectangle((0, 690, canvas_width, canvas_height), fill="#fffaf2")
    draw.rounded_rectangle((48, 742, canvas_width - 48, canvas_height - 52), radius=34, fill="#fffef9", outline="#d9d0bd", width=3)
    draw.rectangle((48, 742, 66, canvas_height - 52), fill="#a86a1f")

    title_font = load_font(72, bold=True)
    body_font = load_font(40, bold=False)
    footer_font = load_font(34, bold=True)

    title = (copy.get("title") or "AVISO IMPORTANTE").upper()
    message = copy.get("message") or ""
    footer = copy.get("footer") or "Administracion"

    title_text = wrap_for_width(draw, title, title_font, canvas_width - 172)
    draw.multiline_text((86, 790), title_text, fill="#13343b", font=title_font, spacing=6)
    body_text = wrap_for_width(draw, message, body_font, canvas_width - 172)
    title_height = multiline_text_height(draw, title_text, title_font, spacing=6)
    draw.multiline_text((86, 830 + title_height), body_text, fill="#233238", font=body_font, spacing=14)
    footer_text = wrap_for_width(draw, footer, footer_font, canvas_width - 172)
    draw.multiline_text((86, 1270), footer_text, fill="#8a5a22", font=footer_font, spacing=10)

    file_name = f"cartelera_{uuid.uuid4().hex[:8]}.jpg"
    file_path = output_dir / file_name
    poster.save(file_path, format="JPEG", quality=92)
    return {
        "path": str(file_path.resolve()),
        "file_name": file_name,
        "mime_type": "image/jpeg",
        "media_url": f"/media/{file_name}",
        "title": title,
    }


def place_notice_images(poster, image_paths: list[str], canvas_width: int) -> None:
    from PIL import Image

    valid_paths = [Path(path) for path in image_paths if Path(path).exists()]
    if not valid_paths:
        return
    if len(valid_paths) == 1:
        source = Image.open(valid_paths[0]).convert("RGB")
        source = fit_cover(source, canvas_width, 720)
        poster.paste(source, (0, 0))
        return

    primary = Image.open(valid_paths[0]).convert("RGB")
    primary = fit_cover(primary, 700, 720)
    poster.paste(primary, (0, 0))

    thumb_y = 0
    thumb_height = 228
    thumb_width = 340
    for image_path in valid_paths[1:3]:
        thumb = Image.open(image_path).convert("RGB")
        thumb = fit_cover(thumb, thumb_width, thumb_height)
        poster.paste(thumb, (740, thumb_y))
        thumb_y += thumb_height + 18


def fit_cover(image, width: int, height: int):
    scale = max(width / image.width, height / image.height)
    resized = image.resize((int(image.width * scale), int(image.height * scale)))
    left = max(0, (resized.width - width) // 2)
    top = max(0, (resized.height - height) // 2)
    return resized.crop((left, top, left + width, top + height))


def load_font(size: int, bold: bool = False):
    try:
        from PIL import ImageFont
    except ImportError as exc:
        raise AiReplyError("Pillow no esta instalado.") from exc
    font_path = "C:\\Windows\\Fonts\\arialbd.ttf" if bold else "C:\\Windows\\Fonts\\arial.ttf"
    return ImageFont.truetype(font_path, size=size)


def wrap_for_width(draw, text: str, font, max_width: int) -> str:
    words = str(text or "").split()
    if not words:
        return ""
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return "\n".join(lines)


def multiline_text_height(draw, text: str, font, spacing: int = 0) -> int:
    bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing)
    return max(0, bbox[3] - bbox[1])


def generate_pollinations_image(
    settings: Settings, prompt: str, output_dir: Path
) -> dict[str, str]:
    width, height = image_size_parts(settings.ai_image_size)
    url = (
        "https://image.pollinations.ai/prompt/"
        + quote(prompt)
        + f"?width={width}&height={height}&nologo=true"
    )
    request = urllib.request.Request(
        url, method="GET", headers={"User-Agent": "Mozilla/5.0"}
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.ai_timeout_seconds
        ) as response:
            data = response.read()
            mime_type = response.headers.get_content_type() or "image/jpeg"
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
        raise AiReplyError(f"No se pudo generar la imagen: {exc}") from exc
    extension = "png" if "png" in mime_type else "jpg"
    file_name = f"ai_{uuid.uuid4().hex}.{extension}"
    file_path = output_dir / file_name
    file_path.write_bytes(data)
    return {
        "path": str(file_path.resolve()),
        "file_name": file_name,
        "mime_type": mime_type,
        "media_url": f"/media/{file_name}",
    }


def generate_openai_image(
    settings: Settings, prompt: str, output_dir: Path
) -> dict[str, str]:
    if not settings.ai_api_key.strip():
        raise AiReplyError("OPENAI_API_KEY no esta configurada para imagenes.")
    payload = {
        "model": settings.ai_image_model,
        "prompt": prompt,
        "size": settings.ai_image_size,
    }
    request = urllib.request.Request(
        f"{settings.ai_image_base_url.rstrip('/')}/images/generations",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.ai_timeout_seconds
        ) as response:
            parsed = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AiReplyError(f"Error de imagen {exc.code}: {detail[:300]}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise AiReplyError(f"No se pudo generar la imagen: {exc}") from exc
    items = parsed.get("data") or []
    if not items:
        raise AiReplyError("El proveedor no devolvio imagen.")
    item = items[0]
    if item.get("b64_json"):
        data = base64.b64decode(str(item["b64_json"]))
    elif item.get("url"):
        data = download_image_url(str(item["url"]), settings.ai_timeout_seconds)
    else:
        raise AiReplyError("El proveedor no devolvio una imagen valida.")
    file_name = f"ai_{uuid.uuid4().hex}.png"
    file_path = output_dir / file_name
    file_path.write_bytes(data)
    return {
        "path": str(file_path.resolve()),
        "file_name": file_name,
        "mime_type": "image/png",
        "media_url": f"/media/{file_name}",
    }


def download_image_url(url: str, timeout: int) -> bytes:
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def image_size_parts(size: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{2,4})x(\d{2,4})", size.strip())
    if not match:
        return 1024, 1024
    return int(match.group(1)), int(match.group(2))


def conversation_input(
    prompt: str, messages: list[dict[str, Any]], contact_name: str = ""
) -> list[dict[str, str]]:
    conversation = []
    system_text = (prompt or DEFAULT_BOT_PROMPT).strip()
    if contact_name:
        system_text += f"\nEl contacto se llama {contact_name}."
    conversation.append({"role": "system", "content": system_text})
    for message in messages[-16:]:
        direction = str(message.get("direction", ""))
        role = "assistant" if direction == "outbound" else "user"
        text = str(message.get("body", "") or "").strip()
        if not text or text.startswith("{"):
            continue
        conversation.append({"role": role, "content": text})
    if len(conversation) == 1:
        raise AiReplyError("No hay texto para responder.")
    return conversation


def generate_ollama_reply(
    settings: Settings,
    prompt: str,
    messages: list[dict[str, Any]],
    contact_name: str = "",
    timeout_seconds: int | None = None,
) -> str:
    payload = {
        "model": settings.ai_model,
        "messages": conversation_input(prompt, messages, contact_name),
        "stream": False,
    }
    request_timeout = timeout_seconds or settings.ai_timeout_seconds
    request = urllib.request.Request(
        f"{settings.ai_base_url.rstrip('/')}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=request_timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AiReplyError(f"Error de Ollama {exc.code}: {detail[:300]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise AiReplyError(f"No se pudo contactar Ollama: {exc}") from exc

    message = data.get("message") or {}
    text = str(message.get("content", "") or "").strip()
    if text:
        return text
    raise AiReplyError("Ollama no devolvio texto.")


def generate_openai_reply(
    settings: Settings,
    prompt: str,
    messages: list[dict[str, Any]],
    contact_name: str = "",
) -> str:
    if not settings.ai_api_key.strip():
        raise AiReplyError("OPENAI_API_KEY no esta configurada.")

    payload = {
        "model": settings.ai_model,
        "input": conversation_input(prompt, messages, contact_name),
        "max_output_tokens": 500,
    }
    request = urllib.request.Request(
        f"{settings.ai_base_url.rstrip('/')}/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.ai_timeout_seconds
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AiReplyError(f"Error de IA {exc.code}: {detail[:300]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise AiReplyError(f"No se pudo contactar la IA: {exc}") from exc

    text = str(data.get("output_text", "") or "").strip()
    if text:
        return text
    for item in data.get("output", []) or []:
        for content in item.get("content", []) or []:
            if content.get("type") in {"output_text", "text"} and content.get("text"):
                return str(content["text"]).strip()
    raise AiReplyError("La IA no devolvio texto.")
