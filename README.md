[![Certified AI Slop Pro Max](https://narusenia.github.io/ai-slop-badge/badges/ai-slop-deluxe.svg)](https://narusenia.github.io/ai-slop-badge/)

# matrix-tts-bot

Matrix の通話（MatrixRTC / LiveKit）に「参加者」として入って、部屋のテキストを
VOICEVOX で読み上げるボット。ブラウザは使わないので軽い。

## できること

- `!tts join` を打った部屋の通話に入り、その部屋の新着テキストを読み上げる
- 部屋ごとに独立したセッション。別 space の部屋、連合先のホームサーバの部屋にも同時に入れる
- 読み上げの声・速さ・ピッチ・抑揚・音量は**ユーザーごと**に保存され、その人の発言はその人の声で読まれる
- 音声は E2EE（per-participant 鍵）で送る。鍵は `m.call.encryption_keys` でメンバーに配る
- VOICEVOX は「既に動いている API を叩く」か「docker で自前で起動する」かを設定で選べる
- 接続先のホームサーバは設定で変更できる

## できないこと / 制限

- 旧来の 1:1 VoIP 通話（P2P メッシュ）には入れない。Element Call 系のグループ通話が対象
- 他の人の声を復号して聞き取る（STT）は未実装。今回の E2EE は「自分が喋る」方向だけ
- `!tts join` / `!tts leave` は部屋の誰でも実行できる（個人用アカウント前提）
- このコンテナでは docker デーモンが無いので `voicevox.mode = "docker"` は動かない

## 準備

```bash
uv sync
cp config.example.toml config.toml
cp .env.example .env && chmod 600 .env
```

`.env` にボットの access token を書く（チャットや設定ファイルに直書きしない）。

```dotenv
TTBOT_MATRIX_HOMESERVER=https://matrix.org
TTBOT_MATRIX_USER_ID=@your-bot:matrix.org
TTBOT_MATRIX_DEVICE_ID=TTBOTDEVICE
TTBOT_MATRIX_ACCESS_TOKEN=syt_...
```

VOICEVOX はどちらか:

```bash
# A. 既に動いているものを使う（config.toml の url を合わせる）
mode = "http"
url = "http://127.0.0.1:50021"

# B. docker で起こす（dockerd があるホストで）
mode = "docker"
docker_image = "voicevox/voicevox_engine:cpu-latest"
```

`device_id` は固定の文字列でよい。`membershipID` と LiveKit の identity の突き合わせに使う。

## docker compose で建てる

```bash
cp config.example.toml config.toml      # 無いと docker がディレクトリを作ってしまう
cp .env.example .env && chmod 600 .env  # access token を書く
docker compose up -d --build
docker compose logs -f bot
```

- `bot` と `voicevox`（`voicevox/voicevox_engine:cpu-latest`）の2サービス。エンジンは `127.0.0.1:50021` にだけ開ける
- コンテナ内のボットは `http://voicevox:50021` を叩く（compose が `TTBOT_VOICEVOX_*` を設定する）
- 外のエンジン（自宅ホストの VOICEVOX など）を使うなら、`.env` に `TTBOT_VOICEVOX_URL=http://192.168.x.x:50021` を書いて `voicevox` サービスと `depends_on` を消す
- `config.toml` は `/app/config.toml` に読み取り専用でマウント、`./data` が DB（join 状態・ユーザーごとの声）の置き場
- `voicevox.mode = "docker"` は「ボットをホストで直接動かして、docker でエンジンを起こす」用。コンテナの中では使わない

## 使い方

```bash
uv run python -m ttbot --print-config           # 解決後の設定（秘密は伏せ字）
uv run python -m ttbot --voicevox-check         # VOICEVOX に繋がるか
uv run python -m ttbot --print-join             # 出す予定の call.member を確認して終わる
uv run python -m ttbot --dry-run                # sync してコマンド解釈だけログ（通話には入らない）
uv run python -m ttbot                          # 本番（常駐）
uv run python -m ttbot --say 'てすと' --room '!room:server'   # 1回だけ喋って抜ける
```

## コマンド

| コマンド | 動き |
| --- | --- |
| `!tts join` | この部屋の通話に入る（以降、新着テキストを読む） |
| `!tts leave` | 通話から抜ける |
| `!tts voice 3` / `!tts voice ずんだもん` | 自分の声を変える |
| `!tts param speed=1.2 pitch=-0.05 intonation=1.0 volume=1.0` | 自分の声の調整 |
| `!tts show` | 自分の設定を見る |
| `!tts on` / `!tts off` | 自分の発言の読み上げを再開 / 停止 |
| `!tts say <文>` | その場で1回だけ読む |
| `!tts status` | どの部屋に入っているか |
| `!tts help [コマンド]` | コマンド一覧、または1つぶんの説明（`!tts` だけでも同じ） |

## 仕組み

1. `org.matrix.msc3401.call.member` を書いて「通話にいる」ことを示す（`focus_active` 必須・`expires` は相対ミリ秒）
2. 部屋側の `livekit_service_url` を取り、自分のホームサーバの OpenID で `/sfu/get` から JWT をもらう
3. 部屋が暗号化されているときだけ、鍵を作って `m.call.encryption_keys` を Olm で暗号化して配り、`key_provider.set_key` で送出を暗号化する
4. `/streaming_synthesis` で VOICEVOX の音声を**届いた順に**受け取り、`AudioSource`（48kHz mono）に流す。映像は出さない（`m.call.intent = audio`）。ストリーミング非対応のエンジンなら `/synthesis` に落ちる
5. 部屋ごとに 1 本のキューで順番に喋る。送信は 20ms 締切の等速ポンプで、喋ってない間は無音を流す（途切れさせない）

## 注意

- 通話の E2EE は**部屋の暗号化に合わせる**。暗号化されていない部屋では、こちらも LiveKit の E2EE を切らないと相手が復号できない
- `call.member` は matrix-js-sdk の Session 形式に合わせている（`focus_active` 必須、`expires` は相対ミリ秒、`foci_preferred` に SFU、state_key は `_user_device_m.call`）。形が崩れると Element はメンバーを黙って捨てる
- E2EE の鍵イベントは Olm で暗号化して送る（平文は Element が無視する）。暗号化された部屋でしか送らない
- crypto の状態は `data/nio/` に置くので、**消すと端末が作り直されて未検証の新しい端末に見える**（相手側で再検証が要る）
- 自分の投稿には反応しない（返事が返事を呼ばないように、送信者チェックを最初にしている）

## テスト

```bash
uv run pytest -q
```
