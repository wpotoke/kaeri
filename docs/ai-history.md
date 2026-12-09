# История работы с AI

Фрагменты переписки по проекту приведены в порядке работы. Сохранены продуктовые решения, уточнения и ответы, повлиявшие на реализацию. Исходный чат также содержал сообщения по другим задачам и служебные данные локальной среды. В эту выборку они не входят.

## Выбор задания

**Пользователь**

> чекни что там за проекты коротко расскажи о них

**Codex**

Изучил пять вариантов тестового задания. Для «Живого собеседника» отметил вымышленную жизнь персонажа, память, обновляемое настроение, городские новости и управляемую адаптацию. Короткий обзор других вариантов в этот файл не включён.

**Пользователь**

> давай сделаем 3 варик на фастапи с ai от нвидиа бесплатным
>
> давай обсудим сначала

**Codex**

> Один вариант — **Мира, иллюстратор из Петербурга**. Она с подругой готовит небольшой журнал к ярмарке. Вчера у них сорвалась печать, сегодня они нашли новую типографию. Пока тебя не было, у неё что-то произошло. Когда ты возвращаешься, она может сама рассказать об этом, и по переписке чувствуется, что у неё изменилось настроение.
>
> По технике я бы взял **FastAPI + SQLite + NVIDIA NIM**. FastAPI обновляет настроение, память и настройки, SQLite их хранит, а модель получает нужный контекст и пишет реплику от лица Миры.

## Аватар, голос и хранение

**Пользователь**

> демо режим не нужен
>
> я просто хочу использовать от nvidia бесплатную иишку там вроде такие есть
>
> но надо сделать под anthropic openai google модельки по апи у проверяющих может не быть или им лень эту инвидиа делать там же зайти зарегаться нужно
>
> sqlite нафиг сразу postgre

В этом же сообщении пользователь привёл полное ТЗ. Оно требует биографию и друзей, чат с памятью и эмпатией, настроение и причины его изменения, непротиворечивые истории, реальные новости с источниками, адаптацию с журналом и сбросом и адаптивный интерфейс с состояниями ожидания и ошибок.

**Пользователь**

> так фронт на чем писать будем ? react ?
>
> можем ли мы анимировать какую то девушку я это представляю так есть чат как например в любом месенджере
>
> есть иконка тоесть даже не профиль а просто иконка того с чем мы говорим, ее эмоциальный фон я хочу передать через анимацию и возможно щас добавим ей сразу речь тоесть будет еще возможность ей позвонить
>
> https://github.com/debpalash/VoiceStudio
>
> вот чекни бесплатный аналог 11labs
>
> когда ai будет разбирать о чем мы говорим например там я упал и повередил ногу то она будет клисифицировать это как плохое событие сочувствовать нам голосом или в чате и будет у аватара так скажем эмоция сожаления грусти и потом подбадривание или успокаивание и голосом и эмоцией
>
> это и в обратную сторону должно работать

**Codex**

> Да, я бы взял **React + TypeScript + Vite** для фронта и **FastAPI + PostgreSQL** для бэка. Интерфейс — привычный мессенджер. В шапке маленький живой портрет Миры и кнопка звонка. Во время звонка портрет раскрывается крупнее, а переписка и расшифровка остаются в одном чате.
>
> Я бы хранил **настроение Миры** и **реакцию на конкретную фразу** отдельно. Она может радоваться удачному дню и при этом отреагировать на твою новость с сочувствием. Модель возвращает текст и подсказки для мимики и подачи, а FastAPI применяет правила изменения настроения и записывает причину.
>
> **VoiceStudio подходит для интеграции.** У него есть локальный ElevenLabs-совместимый API с распознаванием речи и потоковой озвучкой. Для русского с управлением интонацией у него есть **VoxCPM2**. На этом ПК видна AMD Radeon, поэтому для первого звонка я бы также проверил **Supertonic 3 на CPU**.

## Реализация

**Пользователь**

> давай тогда делай на react fastapi и postgres, с 2d аватаром и звонком чтобы и лицо и голос передавали эмоции. nvidia по умолчанию, openai claude и gemini тоже подключи. без демо режима и учти все тз
>
> рол придумай сам я вообще подумал что она будет по апи читать новости москвы и уже на их основе будет работать ее жизнь но можно и просто не усложнять тут придумай что она там допустим учиться где то в мгу и все такое чем то занимается и тд по тз
>
> только назови там к примеру кэри ну что такое не совсем реальное имя в общем без связи с частоиспользуемыми именами

**Codex**

> Соберу Кэри как вымышленную студентку МГУ. Её истории будут развиваться между визитами, а реальные новости Москвы можно будет обсудить в чате. Для интерфейса продолжу работу с frontend-скиллом, для портрета подключу ImageGen.

**Пользователь**

> какая моделька лучше пододйет то вообще нам нужна не чтобы думала не слишком долго и отвечала быстро

К сообщению приложена страница Kimi K3.1 Pro в каталоге NVIDIA.

**Codex**

> Для Кэри оставляю GLM‑5.3‑Flash с `reasoning_effort=low` и короткими голосовыми репликами. Документация этой модели подтверждает режим `low`. Фактическую задержку смогу замерить после первого запроса с ключом.

**Codex**

> Портрет готов в шести выражениях. Сообщение теперь сохраняется в PostgreSQL перед вызовом модели, а новости получаю из официальной RSS-ленты Москвы. Собираю экран чата и подключаю к нему голосовой разговор.

**Codex**

> Звонок в браузере прошёл через распознавание, озвучку двух фраз и смену выражения. Расшифровка сохранилась в чате. Ответ провайдера в этом тесте был подставным, поэтому задержку NVIDIA пока не замерял. Собираю скриншоты, README и историю проекта.

## Проверка провайдеров

**Пользователь**

> а там нужен номер такчто не прокатит нужно что то бесплатное поресерчи в общем

**Codex**

Проверил бесплатную квоту и форму регистрации OpenRouter, а также запуск локальной модели через Ollama. Gemini уже был доступен в проекте как провайдер при наличии ключа.

**Пользователь**

> давай попробуем тогда с гуглом потом с openai потом уже с openrouter

Пользователь передал тестовые ключи. Для сохранённой истории значения заменены на `[ключ скрыт]`.

**Пользователь**

> Google пока пропускаем

**Codex**

> OpenAI вернул `429`, пробная реплика сохранилась с ошибкой. Ключ OpenRouter получил. Подключаю бесплатную модель и проверю её ответ через тот же чат.

**Codex**

> OpenRouter ответил за 3,01 секунды, стоимость запроса — $0. Кэри вернула две фразы с метками эмоций, и ответ сохранился. Запускаю Кэри с OpenRouter на `localhost:8080`.

## Портрет

Промпт для встроенного ImageGen. [Файл в проекте](../frontend/public/kaeri.png)

> Production raster sprite atlas for a Russian-language chat app. Make one landscape 3:2 image divided into exactly three equal columns and two equal rows, six edge-to-edge square cells with no separators, border, letters, graphics or labels. Each cell has the SAME fixed camera, lighting, clothing, identical pose and identical background. The same ORIGINAL fictional adult young woman, age 21, a Moscow student recording a sound map, appears waist up centered in each square. She has a short chin-length deep brown bob with a lightly swept fringe, dark brown eyes, expressive neatly inked eyebrows, a single yellow hairpin, a muted ultramarine blue zip jacket over an off-white crewneck, and ochre over-ear headphones resting around her neck. Flattering friendly animated editorial illustration, elegant crisp ink outlines, rich but balanced color blocks, subtle printed-paper texture on the character only, warm expressive face shape, grown-up contemporary 2D animation. Background is perfectly solid identical light lavender (#dcd7f1) throughout the whole sheet. Frame her comfortably, crown 12% of the way down each square, eyes around 37%, shoulders and chest below, framing identical pixel-for-pixel except eyes, brows and mouth. Overall image looks like an animation facial-expression turnaround atlas for the same person in the same position.
>
> Order reading left to right. Top left: neutral listening expression, relaxed brows, lips gently closed. Top center: empathy and concern, inner brows slightly raised, lips softly parted, eyes toward viewer. Top right: warm reassuring genuine small smile, kind eyes. Bottom left: genuine joy, bright eyes, a medium open smile. Bottom center: thoughtful, gaze slightly to the side, lips pressed very gently. Bottom right: blinking, both eyes closed, exactly the neutral pose. Variation only in facial details, no pose or body shift. The other cells must closely match the exact same portrait registration of the first frame. No captions, UI, logos, decorations, shadows outside the portrait or watermarks.
