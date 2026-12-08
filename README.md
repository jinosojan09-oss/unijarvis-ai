# UniJarvis AI

A university portal for one shared cohort. Professors publish homework with attachments, post announcements, and update date-based deadlines. Students see published content and can ask the four read-only assistants for help. Professors can edit or delete posts they own. Each account sees its own activity log.

## AI assistants

| Assistant | Access | Role |
| --- | --- | --- |
| Homework | Professor | Drafts an assignment with a deadline |
| Announcements | Professor | Drafts a course announcement |
| Deadline editor | Professor | Drafts a deadline change for owned homework |
| Course calendar | Both | Reads coursework dates |
| Course Q&A | Both | Answers from recent published content |
| Study coach | Both | Suggests coursework plans |
| Course digest | Both | Summarizes recent posts |

The portal uses the OpenJarvis cloud inference engine with Groq. Automatic mode routes each request to one of the eligible assistants. Publishing requires confirmation in the dashboard or a single-use Telegram confirmation command within 15 minutes. Prompt text and relevant excerpts from published posts are sent to Groq. Activity records identify actions, channels, times, and affected records.

## Run locally

Use Python 3.12. Install dependencies if you want live AI or PostgreSQL. Dashboard development works with Python's standard library and SQLite.

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
node --check portal/static/app.js
```

Set `PROFESSOR_INVITE` to an enrollment code. Set `STUDENT_INVITE` to require a separate code for student enrollment. For live AI, set `GROQ_API_KEY` and optionally `GROQ_MODEL` (defaults to `openai/gpt-oss-20b`). Launch with `python -m portal.app` and open [localhost:8000](http://localhost:8000). The default SQLite file is `unijarvis.db`. Set `CAMPUS_TIMEZONE` to an IANA timezone such as `Europe/Riga` when needed. Dates represent the campus calendar day.

## Free-tier deployment

1. Create a [Neon](https://console.neon.tech/) free PostgreSQL project and copy its pooled connection string with TLS. Use a dedicated database for UniJarvis.
2. Connect this repository to Render and deploy the [Render Blueprint](https://render.com/deploy?repo=https://github.com/jinosojan09-oss/unijarvis-ai). The Blueprint selects the Free web service in Frankfurt, enables the health check at `/healthz`, and uses PostgreSQL for durable storage.
3. Enter `DATABASE_URL`, distinct strong `PROFESSOR_INVITE` and `STUDENT_INVITE` values (at least 16 characters), a [Groq API key](https://console.groq.com/keys), the Telegram bot username without `@`, and a random `TELEGRAM_WEBHOOK_SECRET` using only letters, digits, underscores, or hyphens. Share enrollment codes only with the intended cohort. Set credentials in Render's environment settings.
4. Create a bot in Telegram using [BotFather](https://t.me/BotFather). After Render reports a healthy deployment, copy the `TELEGRAM_WEBHOOK_SECRET` from the service environment. Run the following in a trusted terminal. The script prompts privately for the bot token and webhook secret. Keep the bot token out of GitHub and the service logs.

   ```bash
   python -m portal.setup_telegram https://YOUR-SERVICE.onrender.com
   ```

5. Register a professor and a student with their respective invite codes. Publish homework from the professor account and verify the student sees it. In Telegram, link from the dashboard, draft an announcement through the bot, confirm it, and verify that it appears under Announcements and in Recent activity.

Render's free service sleeps after inactivity. A cold start can delay portal access and Telegram responses. Groq and Neon free plans have usage limits. Use synthetic course data for demonstrations.

## Configuration

| Variable | Purpose |
| --- | --- |
| `APP_ENV` | `production` enforces HTTPS cookies, PostgreSQL, and two strong enrollment codes |
| `DATABASE_URL` | PostgreSQL DSN or local SQLite path |
| `PROFESSOR_INVITE`, `STUDENT_INVITE` | Separate enrollment codes |
| `GROQ_API_KEY`, `GROQ_MODEL` | Inference credentials and model selection |
| `TELEGRAM_BOT_USERNAME` | Bot username shown in dashboard linking |
| `TELEGRAM_WEBHOOK_SECRET` | Secret that verifies inbound Telegram updates |
| `TELEGRAM_BOT_TOKEN` | Used only by the webhook registration command |
| `CAMPUS_TIMEZONE` | Campus calendar timezone, set to Europe/Riga on Render |

Homework attachments are capped at 2 MB. Dashboard views show the latest 200 posts and 40 account activity events. A private Telegram chat is required for account linking and commands. The automated test suite runs against SQLite and can run against a **disposable** PostgreSQL database with `TEST_DATABASE_URL` set. The test suite truncates the UniJarvis tables in that test database.
