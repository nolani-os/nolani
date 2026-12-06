<h1 align="center">NolaniOS</h1>

<p align="center">
  <b>A self-hosted workspace in the browser, with an assistant that operates its apps.</b>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#apps">Apps</a> ·
  <a href="#the-assistant">Assistant</a> ·
  <a href="#looks">Looks</a> ·
  <a href="ROADMAP.md">Roadmap</a> ·
  <a href="https://github.com/nolani-os/nolani/discussions">Discussions</a>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue"></a>
  <a href="https://github.com/nolani-os/nolani/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/nolani-os/nolani/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Status: early preview" src="https://img.shields.io/badge/status-early%20preview-orange">
</p>

<p align="center">
  <a href="docs/assets/agent.mp4"><img src="docs/assets/agent.webp" alt="Nolani opens next week in the calendar, adds a task, opens the project brief and writes a Next steps section into it" width="900"></a>
  <br><sub>Nolani opens the calendar, adds a task, opens a document and writes into it (sped up; click for the video in real time)</sub>
</p>

NolaniOS puts files, office documents, mail, calendar, tasks, team chat and video calls,
photos, scanned documents, passwords and a knowledge base on one server of your own. You use
them in one desktop in the browser, on the laptop and on the phone, with one login.

The assistant, Nolani, works in these apps with your permissions. Ask it to open next week in
the calendar, to add a task and show it, or to add a section to the document you have open,
and you watch it happen. Anything that sends, posts or cannot be undone waits for a
confirmation button.

**Early preview.** It runs for one person, a family or a small team. See
[Status](#status) for what is missing.

## Quick start

You need one Linux server with Docker, a user with `sudo` rights in the `docker` group, and
a domain whose `<domain>` and `*.<domain>` records point to the server. Tested on Debian 13
with 8 vCPU, 16 GB RAM and 160 GB disk.

```bash
git clone https://github.com/nolani-os/nolani.git /opt/claraos/src
cp -r /opt/claraos/src/deploy/cell/. /opt/claraos/
cd /opt/claraos
./setup.sh your-domain.example     # builds, starts, sets up sign-in and every app
./run_tests.sh                     # end-to-end checks with a throw-away account
```

`setup.sh` runs the stack with Docker Compose, is idempotent and generates every secret on
the server (`.env`, mode 0600). Put your model key into `.env` as `ANTHROPIC_API_KEY`, then
open `https://home.<domain>`. The first administrator is `akadmin` (password in `.env`), who
creates the other accounts under *User admin*.

**Smaller servers.** `--apps` picks the optional apps: `photos`, `documents`, `browser`,
`office`, `teams`, `odoo`, `inventree`, `superset`, `mautic`, `orangehrm`, or `none` for the
core only. The core needs about 4 GB of RAM at idle. On an 8 GB test server the core plus
all five business apps used 5.7 GB. The choice is remembered; a later run with `--apps`
replaces it.

<details>
<summary>More setup options</summary>

- Server on Hetzner Cloud with OpenTofu: [`deploy/terraform/hetzner-cell`](deploy/terraform/hetzner-cell)
- Backups run nightly (systemd timer). Restore: [`deploy/cell/RESTORE.md`](deploy/cell/RESTORE.md)
- Other model providers: [`deploy/cell/litellm.yaml`](deploy/cell/litellm.yaml)
- MCP endpoint for your own agents: `./setup.sh <domain> --mcp`
- Rename the product and the assistant for your installation: `CLARAOS_PRODUCT_NAME` and
  `CLARAOS_ASSISTANT_NAME` in `.env` (defaults: NolaniOS, Nolani)
- The API verifies every outgoing TLS connection. For services with an internal CA, point
  `CLARAOS_TLS_CA` at a PEM bundle. `CLARAOS_TLS_VERIFY=0` switches verification off
  altogether (not recommended). The mail server's internal certificate is the one exception
  `setup.sh` writes itself (`MAIL_TLS_VERIFY=false`).

</details>

## Apps

| App | What you can do | Built on |
|---|---|---|
| Desktop and mobile shell | Windows, taskbar, start menu, widgets, notifications | NolaniOS |
| Nolani (assistant) | Let it operate the apps, ask about your data, run routines | NolaniOS, with a language model of your choice |
| Files and office | Browse and share files, edit Word, Excel and PowerPoint files in the browser | Nextcloud, Collabora Online |
| Mail | Inbox with rules, turn a mail into a task, event or note | Stalwart |
| Planner | Tasks, projects, calendar, Gantt, time and costs | Vikunja, Nextcloud calendar |
| Teams | Chat, channels, video calls | Matrix (Synapse), LiveKit, Element Call |
| Knowledge and ideas | Pages, collections as tables or boards, idea board | NolaniOS |
| Photos | Timeline, albums, face recognition | Immich |
| Documents | Scans with text recognition, tags, full-text search | Paperless-ngx |
| Passwords | Personal and shared vaults | Vaultwarden |
| Personal browser | A browser in a window; downloads land in your files | Selkies, Chromium |
| Social (optional) | Your own Mastodon and PeerTube | Mastodon, PeerTube |
| Business apps (optional) | ERP/CRM, parts and stock, dashboards, marketing automation, HR | Odoo, InvenTree, Apache Superset, Mautic, OrangeHRM |
| Cases (with Odoo) | Order, replenishment and supplier invoice run on their own and wait only for your approval | NolaniOS |

Apps marked NolaniOS are written in this repository. The others run unchanged in their own
containers. NolaniOS signs you in to them through one identity provider (Authentik, OpenID
Connect), creates your accounts there and gives Nolani tools to use them.

<table>
  <tr>
    <td><img src="docs/assets/planner.webp" alt="Planner with tasks and projects"><br><b>Planner</b>: tasks, calendar, Gantt</td>
    <td><img src="docs/assets/files.webp" alt="Files app"><br><b>Files and office</b>: Nextcloud and Collabora</td>
  </tr>
  <tr>
    <td><img src="docs/assets/knowledge.webp" alt="A recipe collection as a table with number, select, rating and checkbox columns"><br><b>Knowledge</b>: collections as tables, boards and calendars</td>
    <td><img src="docs/assets/teams.webp" alt="A team with channels and a conversation in the General channel"><br><b>Teams</b>: chat, channels and calls</td>
  </tr>
  <tr>
    <td><img src="docs/assets/agent-task.webp" alt="Nolani added a task to the Website relaunch project and shows it in the planner"><br><b>Nolani</b> adds a task and shows it to you</td>
    <td align="center"><img src="docs/assets/mobile-home.webp" alt="Mobile shell" width="160"> <img src="docs/assets/mobile-planner.webp" alt="Planner on the phone" width="160"><br><b>Mobile</b>: the same workspace on the phone</td>
  </tr>
</table>

## The assistant

- **It works in the apps.** Nolani opens windows, jumps to a task or a file, writes into the
  open document and checks the screen afterwards.
- **It acts as you.** Every tool call runs as the signed-in user, never as an administrator.
  The tools are declared per app in [`clara-tools.d/`](clara-tools.d), one YAML file per app.
- **Irreversible actions need a button.** Posting, sending and similar actions wait for a
  click. A "yes" in the chat is not enough, because chat text can be manipulated.
- **Models.** Chat goes through LiteLLM. The shipped configuration uses Anthropic; other
  providers and OpenAI-compatible local servers are set in `deploy/cell/litellm.yaml`.
- **MCP.** A cell can expose its app tools as an MCP endpoint, with per-user keys and read
  or write scopes. Any MCP-capable agent (Claude Desktop, an IDE, your own) can use it.

**What is not in this repository:** the agent runtime that plans and calls the tools. We run
it as a hosted preview for cells. Without it, Nolani is a plain chat assistant and tells you
so. With it, what you ask Nolani to do in the apps is sent to that runtime. The MCP endpoint
does not need it.

## Looks

<p align="center">
  <a href="docs/assets/looks.mp4"><img src="docs/assets/looks.webp" alt="The look changes in the quick settings: from Bloom to Shore, The Medical Company, Orchard and back" width="900"></a>
</p>

The pictures on this page show the Bloom look. Each account picks its own in the quick
settings, and the choice follows the account to every device. Three others, to show how far
a look can go:

<table>
  <tr>
    <td><img src="docs/assets/look-shore.webp" alt="Shore, a beach as a living photo"><br><b>Shore</b>: a living photo. A looping video with a sky that follows the real sun at your location.</td>
    <td><img src="docs/assets/look-corporate-medical.webp" alt="The Medical Company, a light corporate look with the company logo in the start button"><br><b>The Medical Company</b>: the corporate template. A company look from a name, a logo and two colours.</td>
    <td><img src="docs/assets/look-orchard-dark.webp" alt="Orchard, with a menu bar on top and a dock below"><br><b>Orchard</b>: another layout. Menu bar on top, dock below, window buttons on the left.</td>
  </tr>
</table>

Also included: Glass (the default), Meadow (a second living photo) and light variants of
Bloom and Orchard.

A look is a manifest of colour, font and spacing tokens plus a layout (where the bar sits,
dock or taskbar, which side the window buttons are on) and an optional stylesheet. The
corporate template derives all tokens from two colours and measures text contrast (WCAG 2.1)
while doing so. To add your own, put a folder into `packages/skins/src` and rebuild the
frontend; [`packages/skins/README.md`](packages/skins/README.md) describes the format.
There is no theme editor in the interface yet.

## Business apps

<p align="center">
  <a href="docs/assets/nolani-business.mp4"><img src="docs/assets/nolani-business.webp" alt="Nolani creates a customer with two contacts, a note and an opportunity in Odoo, a segment, two email drafts and a campaign in Mautic, checks stock in InvenTree and drafts a purchase order, and shows each result in its window" width="900"></a>
  <br><sub>Nolani at work in Odoo, Mautic and InvenTree (sped up; click for the video in real time)</sub>
</p>

Five optional apps for a company, each a tile on the desktop: **Odoo** (contacts, ERP/CRM),
**InvenTree** (parts and stock), **Apache Superset** (dashboards), **Mautic** (contacts,
campaigns, newsletters) and **OrangeHRM** (employees, leave, time). Switch them on with
`./setup.sh <domain> --apps odoo,inventree,superset,mautic,orangehrm`. Every user signs in
once at the desktop. An account in the app is created on the first visit, with ordinary
user rights (in Superset, the cell's administrators get its admin role).

Nolani works in three of them, always with your own account and rights:

- **Odoo**: find contacts and records, create companies and their contacts, write a note into
  a contact's history, create an opportunity in the CRM pipeline.
- **Mautic**: find and add contacts, build a segment, draft emails to it, build a simple
  campaign. Nothing is sent or published; that stays your click in Mautic.
- **InvenTree**: find parts and what runs low, create a part with stock, book stock in and
  out, draft a purchase order at a supplier.

### Cases: processes that run and wait only for your decisions

<table>
  <tr>
    <td><img src="docs/assets/cases-approval.webp" alt="The Cases app: an order that arrived by mail waits for approval, the card names order number, customer, net amount and why it was not confirmed automatically"><br><b>Approval</b>: a binding step waits with the facts behind it</td>
    <td><img src="docs/assets/cases-log.webp" alt="The log of the case after the approval: event, quotation drafted, confirmation proposed, approved, delivery state read"><br><b>Log</b>: every step, who took it and what came of it</td>
  </tr>
</table>

With Odoo switched on, the **Cases** app lets a business process run from start to end. An
order arrives as a mail in a folder of your mailbox that you name. Nolani finds the customer,
matches the ordered products, drafts the quotation in Odoo and reads the facts. Reading and
drafting run unattended. A binding step becomes an approval card, unless the amount stays
within a limit you set and nothing speaks against it (a new customer, short stock, a
difference between order, receipt and invoice). After your click the case continues by
itself, and every step is in its log.

- **What starts a case:** unread messages in a mail folder of your own mailbox. There is no
  address for outside systems.
- **What it does in Odoo today:** quotation and order confirmation, a purchase order for what
  runs short, the customer invoice for a delivered order, a supplier's invoice drawn from the
  purchase order and posted after a three-way match. Confirming an order or placing a
  purchase order lets Odoo mail the document to the customer or supplier, so these are
  binding steps. It makes no payments. The end-to-end run on a cell covers the order
  confirmation and the supplier's invoice by button; the other steps are covered up to the
  approval card.
- **Who decides:** limits and mail folders are set by button in the app. The rule for what
  may run unattended is code, not a prompt (`packages/api/services/vorgaenge.py`).
- **Model:** the cases are worked through by a small runner in the API, through LiteLLM. They
  do not need the hosted agent runtime.

<details>
<summary>Screenshots of the five apps</summary>

<table>
  <tr>
    <td><img src="docs/assets/business-odoo.webp" alt="Odoo contacts"><br><b>Odoo</b>: contacts and companies</td>
    <td><img src="docs/assets/business-inventree.webp" alt="InvenTree parts list with stock"><br><b>InvenTree</b>: parts and stock</td>
  </tr>
  <tr>
    <td><img src="docs/assets/business-superset.webp" alt="Superset dashboard World Bank's Data"><br><b>Superset</b>: dashboards (example data)</td>
    <td><img src="docs/assets/business-mautic.webp" alt="Mautic contacts with points"><br><b>Mautic</b>: contacts and campaigns</td>
  </tr>
  <tr>
    <td><img src="docs/assets/business-orangehrm.webp" alt="OrangeHRM employee directory"><br><b>OrangeHRM</b>: employee directory, self-service</td>
    <td></td>
  </tr>
</table>

The data in these pictures is invented (`deploy/cell/seed_business.sh`).

</details>

## On your devices

**Companion apps** for Windows, Linux and Android put your server in its own window, with
push notifications and an optional tunnel to a server that is not publicly reachable. They
connect to any NolaniOS server by address. Downloads are on the
[releases](https://github.com/nolani-os/nolani/releases) page (tags `companion-v*`: Windows
installer, Linux AppImage, signed Android APK, with `SHA256SUMS`). Details:
[`packages/desktop`](packages/desktop/README.md), [`packages/android`](packages/android/README.md).

**Nolani Knowledge without a server.** The knowledge app also runs on its own on Linux,
Windows and Android: notes, pages and databases (tables, boards, filters, formulas,
relations) in a local SQLite file, with no server and no account. On the desktop, a local
HTTP API (off by default, loopback only, with a key) lets your own scripts and agents use
it. Downloads are on the same releases page (tags `knowledge-v*`); the Android package is
signed, the Windows installer is not yet. Details:
[`packages/app-knowledge`](packages/app-knowledge/README.md).

## Privacy and security

- Files, mail, calendars and everything else the apps store stay on your server.
- What you write to Nolani is sent to the language model you configure and, when it operates
  the apps, to the hosted agent runtime.
- NolaniOS sends no telemetry, and setup switches it off in the bundled services where they
  offer a switch.
- An installation is called a *cell*: one server with its own accounts and data. Cells are
  independent of each other and cannot be connected yet. Team chat stays inside the cell;
  Mastodon and PeerTube connect only to servers the administrator approves one by one.
- Please do not open public issues for security problems. See [SECURITY.md](SECURITY.md).

## Status

Early preview. Good for yourself, your family or a small team. Not yet for customers.

- **Agent runtime:** hosted, not in this repository (see [The assistant](#the-assistant)).
- **Size:** a full cell runs about 40 containers. A smaller setup for one person is on the
  roadmap.
- **Languages:** English and German. A few texts may still appear in German; please report
  them.
- **Old name:** NolaniOS used to be called ClaraOS. Internal names still carry it (package
  scope `@claraos/*`, API prefix `/api/claraos`, `CLARAOS_*` variables, `claraos_*` tables).
  You do not see them in the interface, and they are renamed step by step.
- **How it is made:** one maintainer with AI coding agents. Every change goes through tests,
  a secret scan and an end-to-end run on a real cell.

## Repository layout

```
packages/
  shell/       the web shell and its built-in apps (React, TypeScript, Vite)
  core/        shared types, stores, domain helpers
  skins/       looks, icons
  api/         FastAPI backend: routers, services, migrations
  app-knowledge/ standalone Knowledge app (Tauri: Linux, Windows, Android)
  desktop/     companion app for Windows and Linux (Tauri, Go daemon)
  android/     companion app for Android
clara-tools.d/ the assistant's tools, one YAML file per app
deploy/
  cell/        Docker Compose stack + setup, backup, restore and test scripts
  terraform/   OpenTofu module for a cell on Hetzner Cloud
docker/        Dockerfiles for the API and the frontend
```

## Contributing

Issues and pull requests are welcome. Good starting points are the
[good first issues](https://github.com/nolani-os/nolani/labels/good%20first%20issue) and the
[roadmap](ROADMAP.md); please read [CONTRIBUTING.md](CONTRIBUTING.md) first. Translations are
especially welcome.

## License

Copyright © 2025–2026 the NolaniOS authors (see the Git history).

NolaniOS is licensed under the **GNU Affero General Public License v3.0 or later**, see
[LICENSE](LICENSE). If you run a modified version as a network service, the AGPL requires you
to offer its source code to the users of that service; set `CLARAOS_SOURCE_URL` so the
shell's "About" page links to your source.

The cell pulls other projects' container images unchanged (Nextcloud, Collabora Online,
Open WebUI, Odoo and others). Their licences apply to them, not to this repository, and a few
carry conditions you should know before commercial use. They are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md#services-with-their-own-terms), together
with the bundled third-party components.

"Nolani" and "NolaniOS" are names of this project. Names and logos of other products are
trademarks of their respective owners and are used only to identify those products; no
endorsement is implied.
