err-mergequeue
==============

*This is a plugin for [errbot](https://errbot.io/)
providing a chat-based GitHub pull request merge queue.*


Installation
------------

### Using Errbot's `!repos install`

Execute `!repos install errbotio/err-mergequeue`.

Dependencies can be installed using `pip install -r requirements.txt` on the command line
or automatically by the bot by setting `AUTOINSTALL_DEPS = True` in your `config.py`.

### Using `pip` (entry point package)

```bash
pip install git+https://github.com/errbotio/err-mergequeue.git
```

Errbot will automatically discover the plugin via the `errbot.plugins` entry point.


Configuration
-------------

1. Generate a GitHub [personal access token](https://github.com/settings/tokens) for the bot account.

2. Talking to Errbot privately as a bot administrator, configure the GitHub token:

   ```text
   !plugin config Merge {'github-token': 'your-github-token'}
   ```

3. In the chat room/channel you want to link to a repository, configure the repository:

   ```text
   !merge config errbotio/errbot
   ```

4. Optionally add saints — users authorized to bless, bump, sink, or excommunicate PRs in the queue
   (using your chat backend's identifier format, e.g., `@username` on Slack):

   ```text
   !merge canonize @gbin
   ```

5. Optionally enable Datadog metrics/events for the room's queue:

   ```text
   !merge statsplugin datadog <api-key>
   ```


Usage
-----

Execute `!help Merge` (or `!merge help`) to get an overview of available commands.

### Examples

```text
!merge ask 123
!merge bless 123
!merge list
!merge status
!merge status -v
!merge bump 123
!merge sink 123
!merge excommunicate 123
!merge rm 123
!merge depth 3
!merge saints
!merge check
```

Once a PR is blessed, the bot keeps up to `depth` PRs updated with their base branch and automatically merges them
once all GitHub review and status check requirements are met.


Testing & Development
---------------------

Requires Python 3.12 or newer.

1. Create a virtual environment and install the plugin with development dependencies:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install ".[dev]"
   ```

2. Run the test suite:

   ```bash
   pytest -v
   ```

3. Run linting, import sorting, and formatting checks (or install the git pre-commit hook):

   ```bash
   ruff check .
   ruff format --check .
   ```

   To run checks automatically before every commit:

   ```bash
   pre-commit install
   pre-commit run --all-files
   ```
