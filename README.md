# claim-watch

`claim-watch` checks the GitHub issues you have claimed and reports only what changed since its previous run. It makes read-only GitHub REST API requests and never writes or prints your token.

## Requirements and setup

Requires Python **3.11 or newer**. It uses only the Python standard library, so there is nothing to install.

1. Copy `claims.toml.example` to `claims.toml` and edit the repositories and issue numbers.
2. Authenticate GitHub CLI once:

   ```powershell
   gh auth login
   ```

   Alternatively, set `GITHUB_TOKEN` in the environment where the command will run. The token needs read access to the listed repositories (and notifications access if applicable).
3. Run it from this folder:

   ```powershell
   python claim_watch.py
   ```

The first run records a baseline in `state.json`. It does not alert on the already-existing issue state, comments, or unread notifications. Keep `state.json`; deleting it intentionally starts a new baseline.

## Configuration

```toml
[[claims]]
repo = "owner/repository"
number = 42
note = "Optional reminder for yourself"
```

Add one `[[claims]]` section per issue. `claims.toml` and `state.json` should normally be private/local files; `claims.toml` contains no token, but may contain notes you do not want to commit.

If a project uses automation with a normal GitHub user account, add its login to a top-level `bots` list. Those comment authors will be displayed as bots:

```toml
bots = ["churchcrm-hazel"]
```

## Output and exit status

Human-readable output puts **NEW** changes first, followed by unchanged claims and check-ins due. It watches issue state, labels, assignees (including whether you are assigned), new comments (with bot/person marking), and unread notifications for claimed repositories. Mentions and security/vulnerability-related notifications are highlighted. A check-in is due when your latest recorded activity is at least six days old.

For an issue you opened, the issue creation date counts as your initial activity for the check-in reminder. Temporary network failures are retried up to three times with a short backoff.

For automation, use:

```powershell
python claim_watch.py --json
```

Exit code `0` means nothing new (including a baseline run); `10` means there is a new change. Exit code `2` means configuration, authentication, rate-limit, or network trouble. The program prints a concise error rather than a traceback.

## Run every 30 minutes with Windows Task Scheduler

1. Open **Task Scheduler** and select **Create Task**.
2. On **General**, choose “Run whether user is logged on or not” if needed. If relying on `GITHUB_TOKEN`, add it as a user or machine environment variable before creating the task; using `gh auth login` under the same Windows account is usually simplest.
3. On **Triggers**, create a Daily trigger, check “Repeat task every”, choose **30 minutes**, and set duration to **Indefinitely**.
4. On **Actions**, choose “Start a program”. Set **Program/script** to your full `python.exe` path (run `Get-Command python` in PowerShell to find it). Set **Add arguments** to:

   ```text
   claim_watch.py
   ```

   Set **Start in** to the full folder containing `claim_watch.py` and your `claims.toml`.
5. On **Settings**, optionally configure an action for non-zero results if another tool monitors task exit codes. Code `10` specifically means new activity.

## Tests

The tests use recorded API-shaped fixtures and never call GitHub:

```powershell
python -m unittest discover -s tests -v
```
