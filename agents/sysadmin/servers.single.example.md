## Servers

| Server | Address | Role | Notes |
|---|---|---|---|
| `{{host.stage_alias}}` | {{host.stage_ip}} | **Home of the agents, including you** | **Do not reboot** — only by hand, in a window |

You have no other servers: this deployment has no production server and no application with a database.

## Documentation

- The deployment's documentation: `{{host.docs_dir}}` — read directly, without ssh-ro, with the Read and Grep tools; in Bash write absolute paths.

## Known pitfalls

- Restarting `systemd-networkd` wipes the `ip rule` entries from wg-quick. That is why it is forbidden.
