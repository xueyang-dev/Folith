# Folith · 译页

<p align="center">
  <img src="folith/resources/brand/folith-lockup.png" alt="Folith · 译页 — Agentic Translation Workspace" width="840">
</p>

<p align="center">
  <strong>Un espacio de trabajo de traducción para documentos largos y localización profesional</strong>
</p>

<p align="center">
  <a href="https://folith.de"><strong>Sitio web oficial (folith.de)</strong></a> · <a href="https://github.com/xueyang-dev/Folith/releases/latest"><strong>Descargar Folith</strong></a> · <a href="#-inicio-rápido">Inicio rápido</a> · <a href="https://github.com/user-attachments/assets/4861f16e-bd8b-4e9f-8b5f-c5fdb9340c5a">Ver demo</a>
</p>

<p align="center">
  <a href="https://folith.de"><img src="https://img.shields.io/badge/Website-folith.de-0052fe" alt="Sitio web oficial folith.de"></a>
  <a href="https://github.com/xueyang-dev/Folith/releases/latest"><img src="https://img.shields.io/github/v/release/xueyang-dev/Folith?label=%C3%BAltima%20versi%C3%B3n&color=0052fe" alt="Última versión"></a>
  <img src="https://img.shields.io/badge/Windows-x64-lightgrey.svg" alt="Windows x64">
  <img src="https://img.shields.io/badge/macOS-15.8.2%2B%20·%20Apple%20Silicon-lightgrey.svg" alt="macOS 15.8.2+ Apple Silicon">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT License"></a>
</p>

<p align="center">
  <a href="README.zh-CN.md">简体中文</a> | <a href="README.md">English</a> | <a href="README.ru.md">Русский</a> | <strong>Español</strong>
</p>

> La versión que se mantiene es el [README en chino simplificado](README.zh-CN.md). Esta página es una traducción; si difieren, prevalece la china. La interfaz de la aplicación está en chino simplificado por defecto, así que los nombres de los controles se dan como aparecen en la interfaz en español (una configuración regional experimental).

---

**Folith · 译页** («páginas traducidas») es un banco de trabajo de escritorio para traducir libros, informes técnicos, monografías académicas y otros documentos largos. Es de código abierto, prioriza el trabajo local y funciona en Windows y macOS. Trata un documento como un trabajo completo: importas un PDF / DOCX / EPUB / TXT / Markdown (escaneados incluidos), primero lee todo el texto y construye un perfil y un glosario, y después traduce por lotes con contexto. Un revisor independiente comprueba cada segmento y tú decides en cada caso. Cuando se supera la puerta de entrega, Folith crea un paquete de entrega trazable.

Traducir un pasaje es fácil. Lo difícil es usar las mismas palabras en el capítulo nueve que en el dos, que tus propias ediciones nunca se sobrescriban, dejar constancia de cada cambio y poder explicar el origen de un archivo entregado. Folith está hecho para eso.

---

## 🎬 Folith en un minuto

https://github.com/user-attachments/assets/4861f16e-bd8b-4e9f-8b5f-c5fdb9340c5a

Un libro, desde la importación hasta la entrega, pasando por la traducción, el cambio de un término y la corrección de la coherencia, en un minuto. Es una grabación real de la pantalla del cliente de Folith (en inglés) mientras traduce del francés al inglés los primeros capítulos de *La vuelta al mundo en ochenta días*, obra de dominio público; se han cortado las esperas y no aparecen archivos reales de usuarios. La escena de la oficina es el [Estudio editorial Folio](#estudio-editorial-folio-vista-opcional), una vista opcional.

---

## 📸 Capturas de pantalla

### Biblioteca de tareas
Las tareas se muestran como portadas, con su estado y su número de segmentos. La barra lateral filtra por en ejecución, listo para entregar, entregado y con errores; también puedes filtrar por proyecto, buscar o cambiar a la vista de lista. Una tarea interrumpida se puede abrir y continuar.

<p align="center">
  <img src="docs/assets/qt-01-tasks.es.png" alt="Biblioteca de tareas de Folith" width="1000">
</p>

### Proyectos: base terminológica y memoria de traducción
La base terminológica y la memoria de traducción se guardan por proyecto. Los términos confirmados se usan automáticamente en las tareas nuevas; los pares de oraciones que superan la revisión entran en la memoria del proyecto y no se mezclan con proyectos ajenos. Cada proyecto puede tener además su propia guía de estilo. «Juicios de traducción» guarda las traducciones de conceptos que has confirmado, con sus motivos, para reutilizarlas en el siguiente libro del proyecto. Se admite importar y exportar XLSX / TBX / TMX.

<p align="center">
  <img src="docs/assets/qt-02-projects.es.png" alt="Base terminológica de proyecto de Folith" width="1000">
</p>

### Ajustes: conexiones de modelo
Las conexiones se añaden en Ajustes → Modelo; ahí también eliges cuál se usa para traducción, revisión y visión.

<p align="center">
  <img src="docs/assets/qt-07-settings.es.png" alt="Ajustes de Folith: conexiones de modelo" width="800">
</p>

### Preparar una tarea
Tras importar, la página de preparación permite elegir los idiomas de origen y destino y el modo de traducción; la tarjeta de cada modo muestra las llamadas y el tiempo previstos. Aquí también se eligen los capítulos que se traducen, el proyecto, el estilo de traducción, la base terminológica y los archivos de entrega. Las opciones que se cambian poco están en los ajustes avanzados: flujo de traducción, segmentación, tamaño del lote (entre 1200 y 8000 caracteres), solicitudes simultáneas, límite de uso y reconocimiento de páginas escaneadas.

<p align="center">
  <img src="docs/assets/qt-06-prepare.es.png" alt="Página de preparación de Folith" width="1000">
</p>

### Banco de traducción
Original y traducción lado a lado, segmento a segmento; el texto original se puede seleccionar y copiar directamente. La barra de pasos superior muestra Preparar → Traducción → Revisión → Entrega. El panel derecho ofrece acciones para el segmento actual: revisar, comentar, retraducir, retraducir según tus indicaciones, hacer una pregunta, añadir a la base terminológica, anotar. En las tareas de PDF puedes abrir la página original: al seleccionar un segmento, se localiza y resalta en ella. En fuentes DOCX, EPUB, TXT y Markdown la misma entrada muestra el contexto original (ruta de títulos, capítulo o número de línea y párrafos vecinos) con el bloque coincidente resaltado.

<p align="center">
  <img src="docs/assets/qt-03-workbench.es.png" alt="Banco de traducción de Folith" width="1000">
</p>

### Estudio editorial Folio (vista opcional)
Muestra el avance de un libro por funciones: archivo, términos, traductor, revisores y entrega tienen cada uno su puesto, así que se ve de un vistazo cuánto se ha hecho y dónde está detenido el trabajo. Al elegir una función, a la derecha aparecen su contenido actual y el siguiente paso. Elige Estudio editorial en Ajustes → General → Espacio de trabajo; se aplica la próxima vez que abras una tarea. El banco de traducción sigue siendo la vista por defecto.

<p align="center">
  <img src="docs/assets/qt-08-studio.es.png" alt="Estudio editorial Folio en Folith" width="1000">
</p>

### Puerta de entrega
Mientras queden segmentos sin traducir o sin revisar, o problemas bloqueantes, la entrega se detiene y se enumera cada motivo con un enlace a los segmentos afectados. Aun así puedes exportar una copia de trabajo de la traducción actual.

<p align="center">
  <img src="docs/assets/qt-04-delivery-gate.es.png" alt="Puerta de entrega de Folith" width="1000">
</p>

### Crear la entrega
La página de entrega muestra una miniatura de cada archivo que se va a crear, así que es fácil distinguir formatos y contenidos. Tras la revisión, el resultado pasa a ser una versión de entrega inmutable con su manifiesto. Después se pueden generar PDF, EPUB, TMX, TBX y JSONL a partir de la traducción terminada, sin volver a traducir.

<p align="center">
  <img src="docs/assets/qt-05-delivery-ready.es.png" alt="Crear una entrega en Folith" width="1000">
</p>

> Las capturas las genera `scripts/qt_showcase_screenshots.py` con documentos de demostración sintéticos; no contienen archivos reales de usuarios.

---

## 🚀 Instalación

Todos los paquetes de escritorio están disponibles en el [sitio web oficial de Folith (folith.de)](https://folith.de) y en la página de la [última versión en GitHub](https://github.com/xueyang-dev/Folith/releases/latest); `<versión>` en los nombres de archivo de abajo es el número de esa versión. La página de la versión publica `SHA256SUMS.txt` para comprobar la descarga. Esto confirma que el archivo está íntegro y no ha sido sustituido; no equivale a una firma.

### Cliente de escritorio para macOS

Descarga `Folith-Qt-<versión>-macos-arm64.dmg`, ábrelo y arrastra Folith a Aplicaciones.

- Requisitos: macOS 15.8.2 o posterior en Apple silicon (serie M). Los Mac con Intel no son compatibles.
- El paquete no está firmado ni notarizado, así que macOS lo bloquea al principio. Abre Folith una vez y cierra el aviso; después ve a Ajustes del Sistema → Privacidad y seguridad, baja hasta Seguridad, pulsa **Abrir igualmente** (en algunas versiones aparece antes **Abrir**) e introduce la contraseña de inicio de sesión. El botón dura alrededor de una hora. **No** desactives Gatekeeper de forma global.
- Tesseract (inglés, chino simplificado, árabe) viene incluido, así que no hay que instalar nada más.
- Verificación (opcional): ejecuta `shasum -a 256 Folith-Qt-<versión>-macos-arm64.dmg` en Terminal y compáralo con `SHA256SUMS.txt`.
- Tras abrirla, añade una conexión de modelo en Ajustes (ver Inicio rápido más abajo).

### Cliente de escritorio para Windows x64

- **Instalador (recomendado):** `Folith-Setup-<versión>-windows-x64.exe`. Ejecútalo, elige una carpeta e inicia Folith desde el menú Inicio. Se instala solo para el usuario actual y no requiere permisos de administrador. Al desinstalar se elimina solo la aplicación; las tareas, términos, memoria y ajustes se conservan en `%LOCALAPPDATA%\Folith`.
- **Portátil:** `Folith-Qt-<versión>-windows-x64.zip`. Haz clic derecho → Extraer todo, mantén junta la carpeta `Folith` extraída y ejecuta `Folith\Folith.exe`. No lo ejecutes desde la vista previa del ZIP.

No hace falta Python, Git ni herramientas de desarrollo. Tesseract (inglés, chino simplificado, árabe) viene incluido; PaddleOCR y LibreOffice no. La plataforma principal es Windows 11 x64; Windows 10 x64 es un objetivo de compatibilidad no verificado y no hay versión para ARM64.

La compilación para Windows no está firmada. SmartScreen puede mostrar un aviso la primera vez: comprueba la suma SHA-256 y elige **Más información → Ejecutar de todas formas**. No desactives la seguridad de Windows de forma global.

### Ejecutar desde el código fuente (desarrolladores)

```bash
git clone https://github.com/xueyang-dev/Folith.git
cd Folith
python -m pip install -e ".[gui]"
python -m folith.qt
```

Requiere Python 3.10+. Para usar solo la CLI, instala con `python -m pip install -e .` (sin PySide6); el cliente de escritorio necesita el extra `gui` (`pip install -e ".[gui]"`), que incluye PySide6. Opcionalmente, instala [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) para localizar las líneas de las páginas escaneadas. Sin él, las páginas escaneadas pasan por completo al modelo de visión.

### Paquete de Python (para desarrolladores)

El paquete `foliothread` existe en PyPI (el módulo del código se llama `folith`), pero **no es la forma recomendada de obtener la aplicación**. PyPI sigue con la versión 0.6.0 y la interfaz Streamlit antigua; no se actualiza junto con las versiones de GitHub y el comando `folith` de allí no inicia el cliente de escritorio. Usa los paquetes de macOS / Windows de arriba o ejecuta desde el código fuente.

---

## ⚡ Inicio rápido

1. **Añade una conexión de modelo**: abre Ajustes → Modelo, pulsa Añadir conexión, elige un proveedor, introduce la clave de API y el nombre del modelo y pulsa Probar y guardar; la conexión solo se guarda si la prueba tiene éxito.
2. **Importa un documento**: en la biblioteca de tareas pulsa Importar o arrastra un archivo PDF / DOCX / EPUB / TXT / Markdown.
3. **Elige un modo**: en la página de preparación, Rápido, Estándar o Exhaustivo. Cada tarjeta muestra las llamadas y el tiempo aproximados para este documento.
4. **Traduce y revisa**: pulsa Iniciar traducción. Al terminar, comprueba el texto segmento a segmento en el banco y después atiende los problemas de la página de revisión.
5. **Crea la entrega**: cuando los problemas estén resueltos y se supere la puerta, pulsa Crear entrega en la página de entrega y obtendrás la traducción, la copia bilingüe, el glosario y el manifiesto. La memoria de traducción y otros formatos se marcan en la página de preparación. Una versión creada ya no cambia; los cambios posteriores se guardan como la versión siguiente.

---

## 🤖 Línea de comandos y agentes de IA

Folith incluye una línea de comandos (`folith`) para que un agente de IA, o un script, gestione tareas de traducción por ti. Usa la misma carpeta de datos y las mismas conexiones guardadas que el cliente de escritorio, y se detiene cuando una decisión necesita a una persona.

**Con un agente de IA.** Dale al agente [`skills/folith-cli/SKILL.md`](skills/folith-cli/SKILL.md) y pídeselo en una frase, por ejemplo: «Traduce book.epub al chino simplificado con Folith y dime el progreso y el consumo». El agente revisa el plan, inicia la tarea, informa del progreso y del consumo, y te devuelve lo que necesite tu decisión.

**Comandos habituales** (lista completa con `folith --help` o `folith schema --json`):

```sh
folith connections --json                       # saved connections (no keys printed)
folith run book.epub --target 简体中文 --connection "<name>" --dry-run --json
folith run book.epub --target 简体中文 --connection "<name>" --json
folith status <job_id> --json                   # progress, blockers, delivery pre-check
folith wait <job_id> --timeout 600 --json       # wait for a task running elsewhere
folith usage <job_id> --json                    # provider-reported usage vs. estimate
folith export <job_id> --working --output ./draft
folith doctor --json                            # data folder, connections, privacy, OCR
```

La CLI también incluye `init` (preparar la carpeta de datos), `run --detach` con `pause` / `cancel` / `retry` / `watch` / `logs`, `run --pages` para rangos de páginas PDF, `export --format` y `snapshots`, búsqueda en `jobs` y `projects`, los comandos de solo lectura `segments` / `findings` / `names` / `validate` / `glossary` / `tm` / `style`, y `propose` / `candidates` para enviar cambios como candidatos que una persona aprueba en el cliente de escritorio.

Novedades de 0.9.0: `consistency` genera un informe de coherencia del libro completo, `bible preview` muestra a qué segmentos afectaría cambiar un nombre, y `approval` envía, aprueba o rechaza una orden de la biblia del libro. `bible apply`, `approval approve` y `approval reject` solo se ejecutan si una persona añade `--confirm`.

Novedades de 0.9.1: `batch plan` / `run` / `resume` traducen una carpeta de libros uno por uno; `--max-calls` y `--max-tokens` limitan el consumo de una tarea (también desde el cliente de escritorio); al llegar al límite se detiene y se conserva lo ya traducido.

Novedades de 0.9.3: `folith run --ocr-mode auto|force|off --ocr-engine auto|tesseract|paddle|online` selecciona el modo y el motor de OCR para documentos escaneados (se guardan en la configuración de la tarea y en el plan de simulación); `--source` fija el idioma de OCR predeterminado al idioma original indicado.

**Acceso por MCP para agentes de IA (nuevo en 0.9.1).** `folith mcp serve` permite que un cliente MCP local lea los proyectos que autorices, envíe sugerencias para que las revises y exporte copias de revisión. Está **desactivado por defecto** y se activa **proyecto por proyecto** en Ajustes. Lo que el agente lea puede enviarse a sus propios servidores. Consulta la [guía de configuración](docs/agent-access.md) (en chino); solo se ha comprobado con un script local, todavía no en Claude Desktop, Cursor ni Cherry Studio.

- Códigos de salida: `0` terminado · `3` detenido por una decisión humana o bloqueado por el modo privacidad · `4` interrumpido o tiempo agotado (la tarea se conserva y se reanuda con `folith resume`) · `5` aún no se puede exportar.
- Aceptar traducciones, aceptar riesgos y crear una entrega se hace en el cliente de escritorio; la CLI solo indica el enlace `gui:` que hay que abrir.
- Desde 0.9.1 los paquetes de escritorio incluyen la línea de comandos: el instalador de Windows añade `folith` al terminal y en macOS se instala desde Ajustes (las versiones anteriores requieren instalar desde el código fuente). Una pasarela local que reenvía a un modelo en la nube (por ejemplo, un relé en `127.0.0.1`) no es «sin conexión»: marca esa conexión como reenvío a la nube.

---

## ✨ Características

| Etapa | Qué ocurre |
| :--- | :--- |
| **Preparar** | Extrae segmentos y descarta ruido como encabezados y pies; las páginas escaneadas las lee el modelo de visión y Tesseract local solo da la posición de cada línea; genera el perfil del documento y candidatos a término, e incorpora los términos y la memoria del proyecto |
| **Traducir** | Lotes según el modo (Rápido / Estándar / Exhaustivo), cada uno con contexto circundante y términos bloqueados; el progreso se guarda continuamente y se puede pausar y reanudar |
| **Revisar** | Un modelo revisor distinto comprueba cada segmento frente al original y ve las traducciones vecinas; edición manual, retraducción según indicaciones, preguntas sobre un segmento; las retraducciones y sugerencias de revisión llegan como candidatos que aceptas o descartas; los segmentos editados se vuelven a revisar |
| **Entregar** | La puerta verifica la integridad y los problemas bloqueantes; se crea una versión inmutable; se exportan traducción, copia bilingüe, términos, memoria y manifiesto |


<p align="center">
  <img src="docs/assets/folith-workflow-es.svg" alt="Flujo de Folith: preparar → traducir → revisar → entregar" width="1000">
</p>

- **📚 Importación de documentos largos y actualización incremental**: PDF / DOCX / EPUB (sin DRM) / TXT / Markdown; tabla virtualizada para manuscritos extensos y retraducción incremental cuando cambia el archivo fuente, sin volver a traducir todo el libro.
- **🧠 Contexto de todo el libro**: antes de traducir se hace un perfil del documento (con muestreo adaptativo para textos largos) y una extracción de términos, de modo que pronombres, abreviaturas y términos concuerden entre páginas.
- **📖 Biblia del libro**: personas, lugares, términos y conceptos de todo el libro en una sola lista, donde aceptas candidatos y cambias traducciones; las entradas bloqueadas automáticamente se marcan aparte. Las relaciones y las formas de tratamiento se incluyen en la indicación de traducción. Se abre desde el panel de términos del banco.
- **🧭 Informe de coherencia y corrección en todo el libro**: encuentra traducciones distintas de un mismo nombre o término; nada cambia hasta que lo previsualizas y lo confirmas.
- **🗂️ Memoria de decisiones**: un concepto puede conservar varias traducciones, cada una ligada a su contexto y con el motivo anotado; al empezar el siguiente libro del proyecto, tú marcas cuáles reutilizar. Las correcciones que repites se convierten en propuestas de reglas de estilo y solo se añaden al proyecto cuando las confirmas.
- **💎 Recursos lingüísticos por proyecto y concordancia**: los términos bloqueados se inyectan en cada solicitud con concordancia morfológica controlada y verificación estricta en la salida; la memoria de traducción y la búsqueda de concordancia bilingüe se mantienen aisladas por proyecto; la guía de estilo del proyecto se incluye en las indicaciones de traducción y revisión y tiene sus propias comprobaciones; la propagación de textos fuente idénticos permite previsualizar y aplicar cambios en un clic.
- **🔍 Revisión independiente, explicación con IA y comprobaciones entre segmentos**: la revisión la hace un modelo aparte, no el traductor evaluándose a sí mismo; los lotes se agrupan por oraciones, así que una oración nunca se parte. La tabla muestra marcadores de QA por fila y el panel de revisión ofrece explicación con IA de solo lectura bajo demanda (con entidades relacionadas e historial de decisiones, sin editar el texto). Los problemas se clasifican por categoría y gravedad, y solo los bloqueantes detienen la entrega.
- **🛡️ Traducciones protegidas**: las retraducciones y sugerencias de revisión se muestran como candidatos junto al texto actual y las diferencias, y solo lo sustituyen si las aceptas; el reemplazo por lotes omite por defecto las traducciones editadas o confirmadas a mano; los segmentos bloqueados permanecen en solo lectura y pueden desbloquearse explícitamente si hace falta. Las decisiones de revisión (problema confirmado, corrección confirmada, conservar la traducción actual) se registran por separado de la edición del texto.
- **🧾 Auditable y reanudable**: las ediciones manuales se registran fielmente y se revisan de nuevo antes de aceptarse; una decisión de revisión entra en la memoria de traducción del proyecto solo después de guardarse; el estado de la tarea se guarda continuamente, y una tarea interrumpida se reanuda desde el último lote completado.
- **📍 Posición en el original**: en las tareas de PDF el banco de trabajo muestra la página original y resalta el segmento seleccionado, así que los escaneados se pueden cotejar línea a línea; en DOCX, EPUB, TXT y Markdown lo resalta dentro de su contexto en la fuente (sin el formato original).
- **📦 Entrega trazable**: DOCX solo con traducción, DOCX bilingüe, EPUB (más EPUB bilingüe, desactivado por defecto), PDF, glosario, TMX, TBX, JSONL y un manifiesto `delivery_manifest.json`; una versión creada no se puede modificar.
- **🔐 Modo de privacidad sin salida a red**: permite restringir la red únicamente a puntos locales de bucle invertido (`127.0.0.1` / `::1` / `localhost`) y bloquear todas las llamadas a modelos remotos y las comprobaciones de actualización en línea.
- **🎓 Modo académico** (desactivado por defecto): exporta el proceso de traducción, la comparación de casos y la reflexión como informe de prácticas, para contextos como la evaluación de másteres de traducción (MTI).

Aquí «agéntico» significa concretamente: un rol de revisor independiente, retraducir un segmento según tus indicaciones y preguntar al modelo sobre un segmento. No cambia tu documento por su cuenta; cada cambio lo confirmas tú y queda registrado.

---

## 🌍 Idiomas, formatos y escala

| | Compatible |
| :--- | :--- |
| **Importación** | PDF (incluidos escaneados) / DOCX / EPUB (sin DRM) / TXT / Markdown; hasta 512 MB por archivo, divide los documentos más grandes antes de importarlos |
| **Archivos de entrega** | DOCX solo con la traducción, DOCX bilingüe, EPUB fluido (más EPUB bilingüe `bilingual.epub`, desactivado por defecto), PDF (el PDF que conserva la maquetación solo se aplica a fuentes PDF), DOCX en formato original (solo fuentes DOCX, desactivado por defecto), glosario, TMX, TBX, JSONL, el manifiesto `delivery_manifest.json` |
| **Recursos lingüísticos** | Glosario y memoria de traducción: importación y exportación XLSX, CSV, TBX (V2), TMX (1.4); JSONL (no lee ni escribe `.ttb` / `.sdltb`) |
| **Idioma de origen** | Detección automática o uno de 21: English, 简体中文, 繁體中文, 日本語, 한국어, Deutsch, Français, Español, Italiano, Português, Русский, Nederlands, Polski, Українська, Tiếng Việt, Türkçe, العربية, فارسی, עברית, اردو, ئۇيغۇرچە |
| **Idioma de destino** | 21: 简体中文, 繁體中文, English, 日本語, 한국어, Deutsch, Français, Español, Русский, Português, Italiano, Nederlands, Polski, Українська, Tiếng Việt, Türkçe, العربية, فارسی, עברית, اردو, ئۇيغۇرچە |

El idioma de origen también guía la ubicación de líneas en las páginas escaneadas (el Tesseract incluido solo trae datos de inglés, chino simplificado y árabe; los paquetes faltantes fallan explícitamente en lugar de recurrir silenciosamente al inglés). Véase [Especificación de compatibilidad y validación de idiomas de traducción](docs/translation-languages.md). No se publican mediciones de velocidad ni de escala, ni hay promesas de tiempo o coste para ningún número de páginas: la calidad y el tiempo dependen del documento y del modelo que elijas. Para cada documento, la página de preparación estima llamadas, tokens de entrada y tiempo para los tres modos; guíate por eso y, para un par de idiomas concreto, prueba antes con un capítulo corto.

> **Alcance de la validación lingüística:** Estas son opciones del catálogo. Los nuevos pares aún no han completado la traducción con modelos reales, la revisión independiente ni la validación en lectores; #10 sigue abierto. Las pruebas de componentes no equivalen a una aprobación de calidad.

---

## ⚙️ Modelos y proveedores

- **Ajustes preconfigurados**: OpenAI, Gemini, DeepSeek, OpenRouter, SiliconFlow, Moonshot / Kimi, Zhipu / GLM, Qwen / DashScope, OpenCode Go.
- **Modelos locales y pasarelas propias**: conexión directa con **Ollama** y **LM Studio** locales (sin escribir la URL base manualmente), además de vLLM o cualquier pasarela compatible con la API de OpenAI.
- **Varias conexiones y razonamiento por rol**: traducción, revisión y visión pueden usar cada una una conexión guardada distinta y configurar por separado el nivel de razonamiento (o desactivarlo) en modelos compatibles (como DeepSeek-R1 y la serie o de OpenAI); la conexión de visión solo se valida si la tarea contiene páginas escaneadas.
- **Catálogo de modelos**: los proveedores compatibles con OpenAI y Gemini pueden obtener la lista de modelos disponibles; que un modelo funcione de verdad lo decide Probar y guardar.

---

## 🔒 Privacidad y datos

- **Modo de privacidad sin salida a red**: al activarlo en Ajustes, Folith solo permite puntos locales de bucle invertido (`127.0.0.1` / `::1` / `localhost`) y bloquea todas las llamadas a modelos remotos y las comprobaciones de actualización en línea. El indicador «totalmente local» se basa en el recuento real de llamadas y se retira si el modo se desactiva a mitad de la tarea. Una pasarela local que reenvía a la nube debe marcarse en su conexión como «Pasarela local · reenvía a la nube»; si no, el modo de privacidad no la bloquea.
- **Quién recibe qué**: en modo normal, el texto del documento y las imágenes de las páginas escaneadas se envían a los proveedores de modelos **que tú configures**, y se tratan según sus condiciones de privacidad. La explicación con IA de solo lectura del panel de revisión envía únicamente campos permitidos (origen, traducción, tipo de problema y resumen de evidencia) y no escribe resultados en la entrega. Asegúrate de que puedes procesar el documento de ese modo.
- **No se sube nada más**: la aplicación no tiene telemetría, analítica ni cuentas. Aparte de los proveedores de modelos, la única petición externa es consultar en GitHub Releases la información de la última versión (comprobación en segundo plano al iniciar, desactivable en Ajustes y omitida en modo de privacidad, o manual con Buscar actualizaciones); una actualización solo se descarga de GitHub si la eliges o si activas la descarga automática (Windows), y no se envían datos de documentos.
- **Los datos se quedan en tu equipo**: tareas, términos, memoria de traducción y ajustes están en el directorio de datos local — macOS: `~/Library/Application Support/Folith/data`; Windows: `%LOCALAPPDATA%\Folith\data`.
- **Cómo se guardan las claves de API**: en un archivo de configuración JSON local dentro del directorio de datos (permisos 0600, legible solo por el usuario actual). **No** están en el llavero del sistema y no tienen cifrado adicional. Las copias de seguridad completas excluyen por defecto los archivos de credenciales de conexión; no sincronices el directorio de datos en lugares compartidos ni lo compartas con otras personas. Consulta el [aviso de privacidad](https://folith.de/privacy/) en el sitio web.

---

## 💰 Coste

Folith es gratuito y de código abierto. Las llamadas a modelos que se hacen al traducir las factura tu proveedor, con tu propia clave de API. La página de preparación estima llamadas, tokens de entrada y tiempo para cada modo (Rápido / Estándar / Exhaustivo) para que puedas compararlos antes de empezar. La estimación es orientativa; el consumo real depende del documento y del modelo. La biblia del libro alarga las indicaciones, así que los tokens de entrada pueden ser más que en 0.8.9.

---

## ⚠️ Limitaciones conocidas

- El triaje inteligente de QA es experimental y está desactivado por defecto.
- La interoperabilidad con archivos bilingües (ida y vuelta segura de XLIFF 1.2 y manejo restringido de XLIFF 2.0 / SDLXLIFF / MQXLIFF sobre muestras sintéticas y conjuntos públicos) no ha pasado pruebas de lectura en los clientes de escritorio Trados Studio o memoQ ni pruebas con traductores reales (aplazado a antes de 1.0); no se leen ni escriben archivos `.ttb` / `.sdltb`. Véase la [declaración de límites de soporte](docs/v0.9.0-acceptance/support-boundary.md) (en chino).
- El paquete de macOS solo es compatible con Apple silicon y macOS 15.8.2 o posterior; no está firmado ni notarizado.
- El paquete de Windows no está firmado; no se ha verificado la compatibilidad con Windows 10 x64, Windows en ARM64 ni máquinas virtuales limpias.
- Algunos elementos de aceptación manual de los paquetes finales (paneles de archivos del sistema, método de entrada chino, suspensión / reactivación, aprobación del primer arranque, un servicio de modelo real, etc.) pueden completarse después de la publicación; lo verificado y lo pendiente de cada versión figura en las [notas de la versión](docs/release-notes-0.9.2.1.md) (en chino) correspondientes.
- No se admiten EPUB con DRM; el EPUB bilingüe (`bilingual.epub`) está desactivado por defecto; márcalo en la página de preparación cuando lo necesites.
- Las imágenes dentro de tablas y cuadros de texto no se conservan en el DOCX traducido; el DOCX bilingüe no contiene imágenes.
- Por defecto se generan archivos nuevos y no se reescribe la maquetación del DOCX original. Con fuente DOCX puede activarse «Traducción en formato original» en las opciones de entrega (`original_format.docx`): escribe la traducción en el archivo original conservando estilos, tablas, notas al pie, encabezados y pies de página. Desactivado por defecto; aún sin aceptación manual nativa en macOS / Windows.
- Los idiomas de interfaz distintos del chino simplificado son experimentales; algunos textos de estado del estudio editorial y de la biblia del libro siguen apareciendo en chino.
- Las tareas grandes (unos 10 000 segmentos) aún se detienen un momento al guardar: una mediana de unos 1,9 s ejecutando desde el código fuente en Windows. Abrir una desde la biblioteca tarda unos 3,5 s.
- La biblia del libro no garantiza nombres más coherentes: las comparaciones con muestras pequeñas no mostraron una diferencia estable.
- Si cambias la traducción de un nombre después de traducir, todos los segmentos cuyo original contiene esa entrada pasan a ser obligatorios y bloquean la entrega hasta que los confirmes uno a uno en la página de revisión.
- El panel derecho del estudio editorial puede mostrar rutas locales completas, con el nombre de tu cuenta del ordenador; compruébalo antes de compartir capturas.
- Las páginas escaneadas las reconoce el modelo de visión y pueden contener errores; compáralas con la página original.
- La revisión automática no sustituye la corrección humana y puede pasar por alto una palabra mal interpretada; lee la traducción completa antes de publicarla.
- Los nombres que no recogió el paso de terminología no se comprueban; añade los importantes al glosario antes de empezar.
- El EPUB exportado puede perder los enlaces entre el texto y las notas, además de cursivas y negritas; las mejoras están previstas para 0.9.3.

---

## 🌐 Idiomas de la interfaz

La interfaz está en chino simplificado por defecto. English, Español, Русский, العربية, Français y Deutsch son experimentales: los textos están completos, y el reflejo completo de la interfaz y la exportación RTL en árabe han pasado la aceptación (véase [Informe de aceptación de árabe](docs/arabic-acceptance-2026-10-26.md)); la revisión independiente por hablantes nativos para otros idiomas sigue en curso. Véase [Apariencia y límites multilingües](docs/i18n/README.md).

---

## ❓ Preguntas frecuentes

**¿macOS bloquea el primer arranque?** La aplicación no está firmada ni notarizada. Ábrela una vez y cierra el aviso; después, en Ajustes del Sistema → Privacidad y seguridad → Seguridad, pulsa Abrir igualmente (en algunas versiones aparece antes Abrir) e introduce la contraseña de inicio de sesión. El botón dura alrededor de una hora. No desactives Gatekeeper globalmente.

**¿Falla Probar y guardar?** Revisa la clave de API, el nombre del modelo y la dirección. Si hay un proxy del sistema o una VPN activa, puede devolver errores como 502; prueba a desactivarla o a excluir el dominio del proveedor. Con una pasarela propia, asegúrate de que sea compatible con la API de OpenAI.

**¿Una página escaneada se reconoció mal?** El reconocimiento lo hace el modelo de visión y puede equivocarse. Compara con la página original en el banco; puedes pasar a un modelo de visión más potente configurando una conexión de visión aparte en Ajustes y volver a escanear.

**¿Se interrumpió una tarea?** El progreso se guarda continuamente. Abre la tarea en la biblioteca y pulsa Continuar traducción; se reanuda desde el último lote completado y los lotes que tuvieron éxito no se repiten.

**¿Cómo actualizo, desinstalo o borro mis datos?** Folith puede comprobar en segundo plano al iniciar si hay una nueva versión en GitHub Releases y mostrar un aviso en la barra lateral (se puede desactivar en Ajustes y se omite en modo de privacidad), o puedes pulsar Buscar actualizaciones manualmente. Desde 0.9.0.1, la aplicación de macOS y la versión instalada de Windows se descargan, verifican, instalan y vuelven a abrirse solas con un clic. Las versiones 0.9.0 y anteriores, y el ZIP portátil de Windows, necesitan el paquete nuevo desde [folith.de](https://folith.de) o la [página de Releases](https://github.com/xueyang-dev/Folith/releases/latest). En macOS, arrástralo a Aplicaciones para sustituir la versión anterior; en Windows, ejecuta el nuevo instalador. Las tareas y los ajustes se conservan.

Antes de actualizar, cierra Folith y haz una copia de toda la carpeta de datos (su ubicación está en la sección de privacidad). En 0.8.9 y versiones anteriores, al guardar se podía sobrescribir una memoria de traducción que no se pudiera leer en ese momento, por lo que recomendamos pasar a la última versión; después no es recomendable volver a una versión anterior. Antes de desinstalar o borrar nada, exporta las traducciones y los TMX / TBX que quieras conservar.

- macOS: arrastrar `Folith.app` a la Papelera elimina solo la aplicación; las tareas y los ajustes se conservan. Para borrar todo, cierra la aplicación y elimina `~/Library/Application Support/Folith`, `~/Library/Logs/Folith` y `~/Library/Preferences/com.folith.QtDesktop.plist`.
- Windows: desinstalar la versión instalada desde Configuración → Aplicaciones, o borrar la carpeta de la versión portátil, elimina solo la aplicación. Para borrar todo, cierra la aplicación y elimina `%LOCALAPPDATA%\Folith`.

### Comentarios

- Sitio web oficial: [folith.de](https://folith.de)
- Errores y sugerencias: [GitHub Issues](https://github.com/xueyang-dev/Folith/issues)
- Correo: xydev@outlook.sa (también accesible desde Ajustes en la aplicación)

---

## 🗺️ Hoja de ruta

**Disponible hoy**: un cliente de escritorio nativo en Qt (instalador / portátil para Windows x64, macOS en Apple silicon); importación de PDF (incluidos escaneados) / DOCX / EPUB / TXT / Markdown con retraducción incremental al actualizar la fuente; tabla virtualizada para documentos largos; el modelo de visión como lector principal de páginas escaneadas; términos, memoria de traducción y concordancia bilingüe por proyecto; modo de privacidad sin salida a red y conexión directa con Ollama / LM Studio locales; varias conexiones de modelo con razonamiento por rol; revisión entre segmentos, marcadores de QA por fila y explicación con IA de solo lectura; propagación de textos fuente idénticos; candidatos que protegen las traducciones humanas; navegación por el contexto original; puerta de entrega y versiones de entrega inmutables; el estudio editorial Folio; la biblia del libro, el informe de coherencia y la guía de estilo del proyecto; la memoria de decisiones y las propuestas de reglas de estilo; la línea de comandos y el acceso por MCP; actualizaciones desde la aplicación. Los cambios de cada versión están en el [registro de cambios](CHANGELOG.md).

**Próximos pasos**:

- [x] Línea de comandos incluida en los paquetes de escritorio y acceso por MCP para agentes de IA (0.9.1)
- [x] Memoria de decisiones: traducciones de términos según el contexto y reglas de estilo que se conservan para el siguiente libro del proyecto (0.9.2)
- [ ] Aprender el estilo de un traductor a partir de sus traducciones anteriores y usarlo en libros nuevos (previsto para 0.9.3)
- [ ] Conservar enlaces de notas, cursivas y negritas en EPUB, e importar más formatos de libro electrónico (previsto para 0.9.3)
- [ ] Firma de código y notarización
- [ ] Aceptación en más versiones de Windows y en una VM limpia
- [ ] Verificación de lectura en Trados Studio / memoQ y pruebas con traductores reales para interoperabilidad CAT bilingüe (antes de 1.0)
- [ ] Aceptación manual nativa en macOS / Windows para reescritura en DOCX original (incluida, desactivada por defecto)
- [ ] Coincidencias aproximadas de la memoria de traducción en indicaciones y aceptación de calidad
- [x] Retraducción incremental cuando cambia el documento fuente

---

## 📖 Documentación

(La mayoría de los documentos del repositorio están en chino.)

- [Sitio web oficial (folith.de)](https://folith.de) · [Guía rápida en línea](https://folith.de/guide/) · [Privacidad](https://folith.de/privacy/)
- [Notas de la última versión (v0.9.2.1)](docs/release-notes-0.9.2.1.md)
- [Declaración de límites de soporte para archivos bilingües](docs/v0.9.0-acceptance/support-boundary.md)
- [Plan de publicación](docs/release-plan.md)
- [Proyectos y memoria a largo plazo](docs/project-memory.md)
- [Compatibilidad de TBX y Trados Studio 2026 `.ttb` (en chino)](docs/tbx-trados-ttb-compatibility.md)
- [Exportación de la traducción a EPUB / DOCX](docs/epub-export.md)
- [OCR y lectura con visión](docs/ocr-subsystem.md)
- [Arquitectura y límites de capacidad](docs/architecture-boundaries.md)
- [Diseño del triaje inteligente de QA (v0.8.1, en inglés)](docs/qa-triage-v0.8.1.md)
- [Registro de cambios](CHANGELOG.md)
- [Cómo contribuir](CONTRIBUTING.md) (en chino)

---

## 📄 Licencia

Publicado bajo la [licencia MIT](LICENSE).
