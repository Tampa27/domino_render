"""
Subida de audios a Supabase Storage usando el protocolo S3.

Variables de entorno necesarias (solo en el backend, NUNCA en la APK):

    SUPABASE_S3_ENDPOINT=https://<project-ref>.supabase.co/storage/v1/s3
    SUPABASE_S3_REGION=<region del proyecto>
    SUPABASE_ACCESS_KEY_ID=<access key id>
    SUPABASE_SECRET_ACCESS_KEY=<secret access key>
    SUPABASE_AUDIO_BUCKET=chat-audio
    SUPABASE_AUDIO_BUCKET_PUBLIC=true
    SUPABASE_SIGNED_URL_TTL=3600
    AUDIO_MAX_MB=10

Opcional:

    SUPABASE_URL=https://<project-ref>.supabase.co
        Base para construir la URL pública. Si no se define, se deriva del
        endpoint S3 quitando el sufijo `/storage/v1/s3`.

El bucket debe existir previamente en Supabase (Storage -> New bucket).
Si `SUPABASE_AUDIO_BUCKET_PUBLIC=false`, se devuelve una URL prefirmada
temporal en lugar de la URL pública.

Nota: las URLs prefirmadas caducan. Para el historial de chat conviene un
bucket público; si el bucket es privado, guarda la ruta del objeto y vuelve
a firmar la URL cada vez que se liste el mensaje.
"""

import functools
import logging
import os
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger('django')

# MIME permitidos -> extensión con la que se guarda el archivo.
ALLOWED_AUDIO_TYPES = {
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/webm": "webm",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/3gpp": "3gp",
    "audio/amr": "amr",
}

DEFAULT_BUCKET = "chat-audio"
DEFAULT_MAX_MB = 10
DEFAULT_REGION = "us-east-1"
S3_PATH_SUFFIX = "/storage/v1/s3"


class AudioUploadError(Exception):
    """Error controlado: el mensaje se puede devolver tal cual al cliente."""


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def get_max_audio_bytes() -> int:
    try:
        max_mb = int(os.getenv("AUDIO_MAX_MB", str(DEFAULT_MAX_MB)))
    except (TypeError, ValueError):
        max_mb = DEFAULT_MAX_MB
    return max(1, max_mb) * 1024 * 1024


def get_audio_bucket() -> str:
    return (os.getenv("SUPABASE_AUDIO_BUCKET") or DEFAULT_BUCKET).strip()


def get_s3_endpoint() -> str:
    endpoint = (os.getenv("SUPABASE_S3_ENDPOINT") or "").strip().rstrip("/")
    if endpoint:
        return endpoint

    base_url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    if base_url:
        return f"{base_url}{S3_PATH_SUFFIX}"

    return ""


def get_public_base_url() -> str:
    """URL base de Supabase (sin `/storage/v1/...`)."""
    base_url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    if base_url:
        return base_url

    endpoint = get_s3_endpoint()
    if endpoint.endswith(S3_PATH_SUFFIX):
        return endpoint[: -len(S3_PATH_SUFFIX)]

    return ""


def _get_s3_config():
    endpoint = get_s3_endpoint()
    access_key_id = (os.getenv("SUPABASE_ACCESS_KEY_ID") or "").strip()
    secret_access_key = (os.getenv("SUPABASE_SECRET_ACCESS_KEY") or "").strip()
    region = (os.getenv("SUPABASE_S3_REGION") or DEFAULT_REGION).strip()
    bucket = get_audio_bucket()

    if not endpoint or not access_key_id or not secret_access_key or not bucket:
        logger.error(
            "Supabase Storage S3 no está configurado: faltan "
            "SUPABASE_S3_ENDPOINT, SUPABASE_ACCESS_KEY_ID, "
            "SUPABASE_SECRET_ACCESS_KEY o SUPABASE_AUDIO_BUCKET."
        )
        raise AudioUploadError(
            "El almacenamiento de audios no está configurado. Contacta a los administradores."
        )

    return endpoint, region, access_key_id, secret_access_key, bucket


@functools.lru_cache(maxsize=4)
def _build_s3_client(endpoint: str, region: str, access_key_id: str, secret_access_key: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=60,
        ),
    )


def upload_audio(content: bytes, content_type: str, scope_id, player_id, folder: str = "chat") -> str:
    """
    Sube un audio al bucket configurado y devuelve su URL pública/prefirmada.

    `scope_id` identifica el chat/mesa/lobby y `folder` la carpeta raíz
    ("chats", "tables", "lobby", ...).

    Esta función es síncrona: debe ejecutarse fuera del event loop
    (por ejemplo dentro de `database_sync_to_async`).
    """
    endpoint, region, access_key_id, secret_access_key, bucket = _get_s3_config()

    extension = ALLOWED_AUDIO_TYPES[content_type]
    now = datetime.now(timezone.utc)
    # Ruta única: <folder>/<scope>/<player>/<AAAAMMDDHH>-<uuid>.<ext>
    # En lobby no hay scope, así que la ruta es <folder>/<player>/<fecha>-<uuid>.<ext>.
    segments = [folder]
    if scope_id not in (None, ""):
        segments.append(str(scope_id))
    segments.append(str(player_id))
    segments.append(f"{now:%Y%m%d%H}-{uuid.uuid4().hex}.{extension}")
    object_path = "/".join(segments)

    s3 = _build_s3_client(endpoint, region, access_key_id, secret_access_key)

    try:
        s3.put_object(
            Bucket=bucket,
            Key=object_path,
            Body=content,
            ContentType=content_type,
            CacheControl="max-age=31536000",
        )
    except ClientError as error:
        logger.error(
            "Supabase S3 rechazó el audio: %s",
            error.response.get("Error", {}),
        )
        raise AudioUploadError("No se pudo guardar el audio. Vuelve a intentar.")
    except BotoCoreError as error:
        logger.error(f"Error de conexión al subir audio a Supabase S3: {error}")
        raise AudioUploadError("No se pudo subir el audio. Vuelve a intentar.")

    encoded_path = quote(object_path, safe="/")

    if _env_bool("SUPABASE_AUDIO_BUCKET_PUBLIC", True):
        base_url = get_public_base_url()
        if not base_url:
            logger.error(
                "Falta SUPABASE_URL (o un SUPABASE_S3_ENDPOINT válido) para "
                "construir la URL pública del audio."
            )
            raise AudioUploadError("No se pudo generar la URL del audio.")
        return f"{base_url}/storage/v1/object/public/{bucket}/{encoded_path}"

    try:
        ttl = int(os.getenv("SUPABASE_SIGNED_URL_TTL", "3600"))
    except (TypeError, ValueError):
        ttl = 3600

    try:
        return s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": object_path},
            ExpiresIn=ttl,
        )
    except BotoCoreError as error:
        logger.error(f"Error al firmar la URL del audio: {error}")
        raise AudioUploadError("No se pudo generar la URL del audio.")


def is_audio_url_from_bucket(url, folder: str = None, scope_id=None) -> bool:
    """
    Comprueba que una URL de audio pertenece a nuestro bucket de Supabase.

    Se usa en los WebSockets para que un cliente no pueda difundir URLs
    arbitrarias (phishing, archivos ajenos, etc.).
    """
    if not isinstance(url, str) or not url:
        return False

    bucket = get_audio_bucket()
    base_url = get_public_base_url()
    endpoint = get_s3_endpoint()

    prefixes = []
    if base_url:
        prefixes.extend(
            (
                f"{base_url}/storage/v1/object/public/{bucket}/",
                f"{base_url}/storage/v1/object/sign/{bucket}/",
            )
        )
    if endpoint:
        prefixes.append(f"{endpoint}/{bucket}/")

    if not prefixes or not url.startswith(tuple(prefixes)):
        return False

    path = url.split("?", 1)[0]
    if folder is not None and f"/{bucket}/{folder}/" not in path:
        return False
    if (
        folder is not None
        and scope_id is not None
        and f"/{bucket}/{folder}/{scope_id}/" not in path
    ):
        return False

    return True
