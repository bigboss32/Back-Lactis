from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    PROJECT_NAME: str = "Quesera ERP"
    VERSION: str = "1.0.0"
    ENVIRONMENT: str = "development"
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = "postgresql+psycopg2://quesera:quesera@localhost:5433/quesera_erp"

    SECRET_KEY: str = "cambiar-en-produccion-por-una-clave-larga-y-aleatoria"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 30
    MAX_LOGIN_ATTEMPTS: int = 5

    # Incluye el puerto del dev-server web de Flutter (verificación local)
    CORS_ORIGINS: list[str] = [
        "http://localhost:4200",
        "http://localhost:8000",
        "http://localhost:5000",
    ]

    UPLOADS_DIR: str = "uploads"
    MAX_UPLOAD_SIZE_MB: int = 10

    FIRST_ADMIN_USERNAME: str = "admin"
    FIRST_ADMIN_PASSWORD: str = "Admin123*"
    FIRST_ADMIN_EMAIL: str = "admin@quesera.local"
    SEED_DEMO_DATA: bool = True

    # ---- Suscripción mensual (pasarela Wompi) ----
    # Las llaves viven SOLO en el .env local (gitignored) y en el dashboard del
    # hosting. Vacías por defecto: la app arranca sin Wompi y falla con un error
    # legible (wompi_no_configurado) al primer uso, nunca al importar.
    WOMPI_BASE_URL: str = "https://sandbox.wompi.co/v1"
    WOMPI_PUBLIC_KEY: str = ""
    WOMPI_PRIVATE_KEY: str = ""
    WOMPI_INTEGRITY_SECRET: str = ""
    WOMPI_EVENT_SECRET: str = ""
    # A dónde devuelve Wompi a la persona cuando termina en el portal del
    # banco (PSE). Si queda vacío, Wompi la deja en su propia pantalla y la
    # persona tiene que volver a la aplicación a mano.
    WOMPI_REDIRECT_URL: str = ""
    # Tarifa mensual en COP para empresas sin tarifa propia (empresas.tarifa_mensual NULL)
    SUSCRIPCION_TARIFA_DEFAULT: int = 100000
    SUSCRIPCION_DIAS_GRACIA: int = 5
    SUSCRIPCION_DIAS_AVISO: int = 5
    SUSCRIPCION_DIAS_PRUEBA: int = 30
    # Secreto del endpoint POST /suscripcion/cobrar-vencidas (vacío = cron deshabilitado)
    SUSCRIPCION_CRON_SECRET: str = ""

    # ---- Adjuntos en Cloudflare R2 (almacenamiento compatible con S3) ----
    # Mismo trato que las llaves de Wompi: viven SOLO en el .env local
    # (gitignored) y en el dashboard del hosting. Vacías por defecto, para que la
    # app arranque sin R2 —en las pruebas y en un portátil sin llaves— y el
    # módulo de reventa siga funcionando completo: lo único que avisa que no está
    # disponible es la parte de adjuntos, y avisa con un mensaje legible, nunca
    # reventando el import.
    #
    # Los objetos son PRIVADOS: no se guardan ni se sirven URLs públicas. Para
    # ver una imagen se firma un enlace al momento (ver app/core/storage.py).
    R2_ENDPOINT_URL: str = ""
    R2_BUCKET: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    # R2 no tiene regiones como AWS: su cliente S3 espera literalmente "auto".
    R2_REGION: str = "auto"

    # Cuánto vive el enlace de VER (el de la pantalla). Corto a propósito: si la
    # URL queda en el historial del navegador, en un log de proxy o en la vista
    # previa de un chat, ya no sirve para cuando alguien la encuentre. Quince
    # minutos alcanzan de sobra para abrir varias fotos con señal mala.
    R2_URL_VER_MINUTOS: int = 15
    # Cuánto vive el enlace de COMPARTIR (el que se manda por WhatsApp). Siete
    # días es el TOPE DURO de una URL firmada con SigV4: más no se puede, aunque
    # se configure. Ver comentario en R2Client.enlace_firmado.
    R2_URL_COMPARTIR_DIAS: int = 7
    # Tamaño máximo por archivo. Una foto de celular pesa entre 2 y 8 MB, así que
    # 10 MB (el tope general de UPLOADS) se queda corto para una foto de un
    # equipo nuevo. 15 MB da aire sin dejar subir un video renombrado a .jpg.
    ADJUNTOS_MAX_MB: int = 15
    # Cuántos soportes caben en una misma compra o venta. Es un soporte de pago,
    # no un álbum: veinte es holgado y evita que un error de la interfaz (o
    # alguien con malas intenciones) llene el bucket a costa del dueño.
    ADJUNTOS_MAX_POR_DOCUMENTO: int = 20

    # ---- Bot de Telegram (los conductores mandan los gastos del viaje) ----
    # Mismo trato que Wompi y R2: las llaves viven SOLO en el .env local (gitignored) y
    # en el dashboard de Render. Vacías por defecto, para que la app arranque sin bot:
    # el webhook responde 404, el barrido no corre y la página lo avisa.
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""  # sin la @, para armar los enlaces t.me/<usuario>
    TELEGRAM_WEBHOOK_SECRET: str = ""
    # Opcional: si queda vacía, la URL del webhook se arma con el Host de la petición
    TELEGRAM_WEBHOOK_URL: str = ""
    # CERRADO POR DEFECTO: vacía = NINGUNA empresa; "*" = todas; si no, UUID separados
    # por comas. Cada lectura le cuesta a la plataforma, así que se abre empresa por
    # empresa y no al revés.
    TELEGRAM_EMPRESAS_HABILITADAS: str = ""
    # Por encima de este valor el bot pregunta antes de anotar, aunque lo haya leído bien
    TELEGRAM_TOPE_PREGUNTAR: int = 1_000_000
    # Un valor leído SOLO de la foto (sin que el texto lo confirme) por encima de este
    # tope se pregunta: una foto mal leída no puede meter una cifra grande sin que nadie
    # la vea.
    TELEGRAM_TOPE_FOTO: int = 200_000
    # Lecturas de la IA por día (hora Colombia): por empresa y en toda la plataforma.
    # Los reintentos también cuentan.
    TELEGRAM_MAX_LECTURAS_DIA_EMPRESA: int = 200
    TELEGRAM_MAX_LECTURAS_DIA_GLOBAL: int = 1000
    # Cuántas horas sirve el enlace de vinculación de un conductor
    TELEGRAM_CODIGO_HORAS: int = 48
    # Si el único viaje en curso salió hace más de estos días, el bot pregunta si el
    # gasto es de ese viaje: un viaje que nadie cerró no debe tragarse gastos de otro.
    TELEGRAM_DIAS_VIAJE_VIEJO: int = 7

    # ---- IA que lee los gastos: Claude (Anthropic) o Gemini (Google) ----
    # Vacía = automático: Claude si está ANTHROPIC_API_KEY; si no, Gemini si está
    # GEMINI_API_KEY. "anthropic" o "gemini" la fijan (y sin su llave, no hay IA).
    IA_PROVEEDOR: str = ""
    ANTHROPIC_API_KEY: str = ""
    TELEGRAM_MODELO_IA: str = "claude-opus-5-5"
    TELEGRAM_ESFUERZO_IA: str = "low"
    GEMINI_API_KEY: str = ""
    GEMINI_MODELO: str = "gemini-flash-latest"

    # ---- Notas de voz a texto ----
    # Vacía = automático: OpenAI si está su llave; si no, Deepgram; si no, Gemini.
    VOZ_PROVEEDOR: str = ""  # "" | openai | deepgram | gemini
    OPENAI_API_KEY: str = ""
    # Configurable porque el nombre del modelo no se probó contra la red
    VOZ_MODELO: str = "gpt-transcribe"
    DEEPGRAM_API_KEY: str = ""
    # Minutos de voz por empresa y por día
    VOZ_MAX_MINUTOS_DIA_EMPRESA: int = 60

    # ---- Respuestas en voz (ElevenLabs) ----
    # Si el conductor manda una nota de voz, además del texto (con sus botones) le llega
    # la respuesta en voz. Sin llave no hay voz y todo sigue igual.
    ELEVENLABS_API_KEY: str = ""
    ELEVENLABS_VOZ_ID: str = "J4vZAFDEcpenkMp3f3R9"
    ELEVENLABS_MODELO: str = "eleven_multilingual_v2"
    # Caracteres de respuesta en voz por empresa y por día (la factura de ElevenLabs)
    HABLA_MAX_CARACTERES_DIA_EMPRESA: int = 6000

    # A dónde lleva el botón «Ver en Lactis» de los mensajes del bot
    LACTIS_FRONT_URL: str = "https://lactis.maroa.co"

    # ---- Gasto en IA (la tarjeta «Gasto en IA» de Transporte > Telegram) ----
    # Solo sirven para ESTIMAR: la factura de verdad está en Google y en ElevenLabs.
    #
    # Precios de Gemini en dólares por MILLÓN de tokens, por modelo. La llave es el nombre
    # que devuelve la API (`modelVersion`, lo que queda en telegram_mensajes.ia_modelo) o
    # su comienzo: vale la llave más larga con que empiece el nombre. Cada modelo lleva
    # tramos con la fecha desde la que rigen (el último cuya fecha ya llegó). Campos:
    # entrada (texto e imagen), audio (entrada de audio, para las notas de voz), salida
    # (incluye los tokens de pensamiento) y cache (entrada leída de la caché). Un modelo
    # que no esté aquí no se estima: la página dice que no se puede calcular.
    # Fuente: aistudio.google.com/docs/pricing (Standard), consultada el 5 dic 2026:
    #  - gemini-3-flash-preview: 0,50 / audio 1,00 / salida 3,00 / caché 0,05.
    #  - gemini-3.8-flash: precio de lanzamiento 0,75 / 3,75 / 0,075 hasta el 31 dic 2026
    #    (un solo precio para todo tipo de entrada); desde el 1 ene 2027, 1,50 / 7,50 / 0,15.
    # En .env va en JSON, en una sola línea.
    GEMINI_PRECIOS_USD_MILLON: dict[str, list[dict[str, str | float]]] = {
        "gemini-3-flash-preview": [
            {"desde": "2025-01-01", "entrada": 0.50, "audio": 1.00, "salida": 3.00, "cache": 0.05},
        ],
        "gemini-3.8-flash": [
            {"desde": "2025-01-01", "entrada": 0.75, "audio": 0.75, "salida": 3.75, "cache": 0.075},
            {"desde": "2027-01-01", "entrada": 1.50, "audio": 1.50, "salida": 7.50, "cache": 0.15},
        ],
    }
    # Tokens que Gemini cuenta por cada segundo de audio (aistudio.google.com/docs/audio).
    # Con esto se estima la transcripción de las notas de voz, que no guarda sus tokens.
    GEMINI_TOKENS_POR_SEGUNDO_AUDIO: int = 32
    # El plan de ElevenLabs: cobra un valor fijo al mes por un cupo de créditos, no por
    # llamada. eleven_multilingual_v2 (y v3/v4) gasta 1 crédito por carácter; los rápidos
    # (ELEVENLABS_MODELOS_MEDIO_CREDITO), 0,5. Por defecto, el plan Creator: 22 USD al mes por 121.000 créditos
    # (elevenlabs.io/pricing, consultada el 5 dic 2026). Es el cupo de TODA la cuenta,
    # no de una empresa.
    ELEVENLABS_PLAN_USD_MES: float = 22.0
    ELEVENLABS_CREDITOS_MES: int = 121_000
    # Los modelos de ElevenLabs que gastan 0,5 créditos por carácter (si su nombre lleva
    # alguna de estas palabras). Los demás gastan 1.
    ELEVENLABS_MODELOS_MEDIO_CREDITO: list[str] = ["flash", "turbo", "conversational"]
    # Pesos colombianos por dólar para mostrar el estimado en pesos. Por defecto, la TRM
    # del 5 dic 2026 (3.523,12). Cámbiela cuando se mueva mucho: es solo para estimar.
    TASA_COP_POR_USD: float = 3523.12

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    # ---- Bot de Telegram: qué está configurado (sin llaves, nada revienta) ----
    @property
    def telegram_configurado(self) -> bool:
        return bool(
            self.TELEGRAM_BOT_TOKEN and self.TELEGRAM_WEBHOOK_SECRET and self.TELEGRAM_BOT_USERNAME
        )

    @property
    def ia_proveedor(self) -> str | None:
        """Quién lee los gastos: "anthropic", "gemini" o None si falta la llave."""
        llaves = {"anthropic": self.ANTHROPIC_API_KEY, "gemini": self.GEMINI_API_KEY}
        fijo = self.IA_PROVEEDOR.strip().lower()
        if fijo in llaves:
            return fijo if llaves[fijo] else None
        return next((nombre for nombre, llave in llaves.items() if llave), None)

    @property
    def ia_configurada(self) -> bool:
        return self.ia_proveedor is not None

    @property
    def voz_proveedor(self) -> str | None:
        """Quién pasa las notas de voz a texto: "openai", "deepgram", "gemini" o None."""
        llaves = {
            "openai": self.OPENAI_API_KEY,
            "deepgram": self.DEEPGRAM_API_KEY,
            "gemini": self.GEMINI_API_KEY,
        }
        fijo = self.VOZ_PROVEEDOR.strip().lower()
        if fijo in llaves:
            return fijo if llaves[fijo] else None
        return next((nombre for nombre, llave in llaves.items() if llave), None)

    @property
    def voz_configurada(self) -> bool:
        return self.voz_proveedor is not None

    @property
    def habla_configurada(self) -> bool:
        """Hay con qué contestar en voz (ElevenLabs)."""
        return bool(self.ELEVENLABS_API_KEY.strip() and self.ELEVENLABS_VOZ_ID.strip())

    @property
    def telegram_bot_id(self) -> int | None:
        """El número antes de los dos puntos del token. None si no hay token o no es un
        token con esa forma (así un token mal pegado no tumba el arranque)."""
        cabeza = self.TELEGRAM_BOT_TOKEN.split(":", 1)[0].strip()
        return int(cabeza) if cabeza.isdigit() else None

    def telegram_empresa_habilitada(self, empresa_id: object) -> bool:
        """Vacía = ninguna, "*" = todas; si no, la lista de UUID separados por comas
        (sin importar mayúsculas ni espacios)."""
        valor = self.TELEGRAM_EMPRESAS_HABILITADAS.strip()
        if not valor:
            return False
        if valor == "*":
            return True
        habilitadas = {parte.strip().lower() for parte in valor.split(",") if parte.strip()}
        return str(empresa_id).lower() in habilitadas


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
