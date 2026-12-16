# Reframed Rehome Bot

Announces in a Discord channel the pets that wait for a new home on a
[Reframed](https://github.com/PetzReframed/Reframed) server (Petz 5's Adoption Center), and says so when one has been adopted.

With rehoming turned on, a player who returns a pet at the Adoption Center may let another player adopt it. The game
server keeps each such pet as a file in a folder of its own. This bot reads that folder: for every pet that newly
waits there it posts one message, with the pet's profile, its picture and the time it was offered. When the
pet has left, the bot edits that same message; it never posts a second one about the same offer.

It has no commands, needs no change to the game server and opens no port. On its own it listens to nothing: it only
sends and edits its own messages. With [drawn pictures](#drawn-pictures-and-buttons) and their buttons turned on, it
also keeps one connection to Discord open, made from its side, to hear presses of those buttons. What happened while
the bot was stopped is caught up when it starts again.

## What a message looks like

While the pet waits:

> **Biscuit** the Calico is looking for a home.
> Breed: Calico\
> Gender: Female\
> Adopted: 12 November 2026\
> Age: Kitten\
> Spayed: No\
> Waiting since: 23 November 2026 10:16\
> 📎 pet.png

For a home-born pet the date is labeled **Born**. When the pet leaves, the bot keeps the profile and edits the heading and departure time. A confirmed adoption adds **Rehomed**. A departure with an unknown outcome adds **Left**.

Young pigs are listed as Piglet and young bunnies as Baby Bunny, including pets saved with the original Pig.dog and Bunny.cat breeds.

With drawn pictures, the picture is a larger drawing of the pet. When the pet has animations too, a row of buttons
sits under it:

> \[ ⬅️ \] \[ 1 / 4 \] \[ ➡️ \]

The arrows show the previous and the next picture: the still drawing first, then each animation, and round again.
The middle button only says which picture is shown and cannot be pressed.

Times are shown by Discord in each reader's own time zone. When the bot was not watching at the time (it was stopped,
or could not read the folder), the last part reads "adopted some time before …" or "left some time before …", with
the time of the bot's next look.

The name and the breed are text from a pet file. They are posted with every punctuation mark escaped, so they cannot
format the message, mention anybody or make a link.

## What the bot can and cannot know

The game server keeps no list and no history of rehomed pets, only the files:

- `available/<id>.….pet` while a pet waits, `claimed/<id>.….pet` while it is out on a visit with a player who may
  adopt it. A visit that ends without an adoption moves the file back.
- Waiting pets stay available regardless of how long they have waited. The game server counts waiting pets and
  pets out on visits toward its limit of 300. Once full, it declines new offers until space opens.
- The server deletes the file when it accepts an adoption. Nothing records the adoption, its time or the adopter.

So:

- **Adopted** means: the file was last seen in `claimed/` and is gone. The server deletes a file there only for an
  accepted adoption.
- **No longer at the Adoption Center** means: the file was last seen in `available/` and is gone. Either the offer was
  taken back (the offering game could not give the pet up after all; this happens within moments of the offer), or a
  whole visit and its adoption fitted between two looks of the bot, or the bot was stopped meanwhile. The bot does not
  guess which. A short `POLL_SECONDS` keeps the second case rare.
- The time of an adoption is the time of the look that found the file gone, so it is late by up to `POLL_SECONDS`.
- **A pet adopted before the bot first saw it is never posted**, whatever the settings: nothing of it is left on the
  server.
- `POST_EXISTING` decides about the pets that are waiting (or out on a visit) when the bot starts for the first time.
  By default they are taken as known: not posted, and nothing is said when they are adopted later. With
  `POST_EXISTING=true` they are all posted at that first start, the one offered first first.
- The same pet offered again later is a new offer with a new ID on the server, and gets a new message.
- Nobody who offered or adopted a pet is named: the server removes the previous owner's name and comments from the
  file before it stores it, and records no adopter. The bot posts only what the game itself shows every player in
  **Petz Looking for a Home**: the name, breed, gender, original adoption or birth date, age category, spay or neuter status, picture and waiting time.

Two limits to know about:

- The server's name check (`PETZ_REHOMING_NAME_FILTER`) refuses an offer whose pet name contains a blocked word, so
  such a pet never reaches the folder. A pet stored before a word was added to the list stays in the folder and the
  game hides it; the bot cannot make that check and would post such a pet with `POST_EXISTING=true`. A message already
  posted is not withdrawn when a word is added later. Delete it in Discord: the bot then leaves it alone.
- The picture is the one saved in the pet's file by the offering player's game, 108×80 pixels, posted three times as
  large. Captured portrait masks preserve each pixel's original coverage. For a listing without a mask, every pixel
  of exact navy (RGB 0, 0, 128) becomes transparent, including isolated patches. Similar colours stay opaque.
  Neither the server nor the bot looks at what it shows. Set `ATTACH_PICTURE=false` to post text alone.

## Drawn pictures and buttons

This part is optional. A separate renderer, built in the Reframed repository, can draw each waiting pet as the game
shows it: a still picture and up to nine short animations. When `PICTURES_HOST_DIR` names the folder it writes to, the
bot posts those drawings instead of the small saved picture. Without it, nothing here applies and the bot works as
described above. The renderer can run from this repository's `compose.yaml`, beside the bot
([set-up](#the-picture-renderer)).

**How the buttons work.** A message shows one picture at a time. When the pet has animations, the arrow buttons
under the picture step through them, and anyone who can see the channel may press them. A press changes the picture
in the message itself, so everybody reading the channel sees the new one. Each button carries the pet's ID and the
number of the picture it shows, so the bot keeps no extra record of them and the buttons go on working after a
restart. A press on a pet that has just left gets a short note that only the presser sees. Set
`PICTURE_BUTTONS=false` to show the drawn still picture alone, without buttons.

**What the bot then does that it did not do before.** It keeps one connection to Discord's gateway open, so that it
hears the presses, and it shows as online. The connection is made from the bot's side, like its other calls to
Discord. The bot still opens no port, has no commands and asks Discord for no events (no privileged intents). It
answers every press within Discord's limit of three seconds with an answer that carries no file, then uploads the
picture into the message. Several presses on one message before its picture is uploaded are served by one upload,
for the newest press. These calls go to the endpoints of the press itself, which have rate limits of their own and
do not count against the bot's global one, so a burst of presses does not hold up the posting of new pets.

**Which picture a message gets**, in this order:

1. The drawn set with its buttons, when the renderer has finished the pet's folder.
2. The drawn still alone, when the set has no animations (or with `PICTURE_BUTTONS=false`).
3. The picture saved in the pet's file, as without drawn pictures, when there is no set in time. A newly offered pet
   waits for its set at most `PICTURE_WAIT_SECONDS` after it was offered, and only while the renderer is running: it
   is not waited for when the renderer's heartbeat is missing or more than two minutes old, or when the renderer
   marked the pet as failed. Pets offered after a waiting pet wait behind it, so the order of posts stays the order
   of offers. When the set appears later, the bot edits the message to show it, one message every look, after the
   new posts. Messages posted before drawn pictures were set up get their set the same way.
   A post showing just the drawn still also gets arrows when animations become available or picture buttons are enabled.
4. Text alone, with `ATTACH_PICTURE=false`.

When the pet leaves, its buttons are removed and the drawn still is shown again, if the renderer still has it.
Otherwise the picture shown last stays.

**The renderer's folder.** The bot only reads it, as UID 10001 like the rehoming folder, so the renderer's files must
be readable by that user. The bot expects:

- `<id>/set.json`, written last and moved into place in one step, so that its presence means the folder is
  complete. `<id>` is the pet's ID as its rehoming file is named. It lists the still and at most nine animations:
  `{"version": 1, "still": {"file": "still.png", "width": W, "height": H, "bytes": N}, "animations":
  [{"file": "anim-01.gif", "clip": 91, "frames": 44, "durationMs": 2200, "width": W, "height": H, "bytes": N}]}`.
- The files it names: `still.png`, a PNG, and `anim-01.gif` to `anim-09.gif`, GIFs, already enlarged for a chat,
  each at most 4 MiB and 1024 pixels a side.
- `<id>.failed` when the renderer gave up on that pet, and `.heartbeat`, touched on every pass of the renderer.

Every file is checked before it is uploaded: only regular files that are not links are read, and their size,
signature and dimensions must match `set.json`. A set that fails a check is not used, and the log says why, once.
The whole contract is in [rehome_bot/drawn.py](rehome_bot/drawn.py).

Limits to know about:

- While the bot is stopped, a press fails with Discord's own message ("This interaction failed").
- A press that had to wait more than two and a half seconds behind others is not answered, because Discord would no
  longer take the answer. Pressing again works.
- Turning drawn pictures or their buttons off later leaves the buttons on messages already posted. They no longer
  answer, and they are removed when the pet leaves.

## Set-up

1. **Create the bot.** In the [Discord Developer Portal](https://discord.com/developers/applications) create an
   application, open **Bot** and copy the token. No privileged intents are needed. For the picture buttons, leave
   **Interactions Endpoint URL** (under **General Information**) empty: when it is set, Discord sends the presses
   there and not to the bot.
2. **Invite it** to your server with the permissions **View Channel**, **Send Messages** and **Attach Files** for the
   channel the pets go to (OAuth2 > URL Generator > scope `bot`). Editing its own messages and answering presses of
   its buttons need no further permission.
3. **Copy the channel's ID**: turn on Developer Mode in Discord (Settings > Advanced), right-click the channel and
   choose Copy Channel ID.
4. **Configure and start**, on the machine that runs the game server:

   ```sh
   cp .env.example .env      # fill in DISCORD_BOT_TOKEN, DISCORD_CHANNEL_ID and REHOMING_HOST_DIR
   docker compose pull
   docker compose up -d
   docker compose logs -f
   ```

`REHOMING_HOST_DIR` is the game server's rehoming folder on the host: the `rehoming` folder inside the game's data
folder (`PETZ_DATA_DIR` in the game's `.env`). The game server must have rehoming turned on
(`PETZ_REHOMING_ENABLED=true`). It creates `rehoming/available` and `rehoming/claimed` the first time a player opens
the list of waiting pets or offers one. Compose does not create the folder: start the bot once `rehoming` exists.
While the two folders inside it are missing, the bot says so once in its log and keeps looking.

The game server's container keeps these folders private to its own user (UID/GID 10001), so this image runs as the
same user. The folder is mounted read only and the bot never writes to it; the server stops rehoming when it finds a
file there that it does not know. The bot keeps its own record in the `state` volume.

For drawn pictures, also set `PICTURES_HOST_DIR` to the folder the renderer writes to. Compose mounts it read only at
`/pictures`. Without it, an empty stand-in is mounted there and the bot does not look at it.

### The picture renderer

The Reframed repository publishes the renderer as `ghcr.io/petzreframed/reframed-pet-picture`, beside the game's own
image and with the same tags. This `compose.yaml` can run it beside the bot, on the machine that runs the game server:

1. Make the pictures folder, writable by the renderer's user, and set `PICTURES_HOST_DIR` to it:
   `sudo install -d -o 10001 -g 10001 <folder>`.
2. Set `PET_PICTURE_IMAGE` to `ghcr.io/petzreframed/reframed-pet-picture:main`, or to the tag the game's image runs
   with. Keep the `COMPOSE_PROFILES` line of `.env.example` below it: that line switches the renderer on. Should your
   Compose leave the line as it is written, set `COMPOSE_PROFILES=pictures` instead.
3. Check that `GAME_NETWORK` is the game server's internal Docker network (`docker network ls` lists it; the game's own
   `compose.yaml` makes `reframed_backend`) and that `PET_PICTURE_BUNDLE_URL` names the game server on it.
4. Log in to `ghcr.io` with an account that may read the package, as for the game's image, then run
   `docker compose pull` and `docker compose up -d`.

The renderer joins only the game's internal network, so it reaches the game server and nothing else. It reads the
rehoming folder read only and writes only the pictures folder and its own `pet-picture-cache` volume. It runs as UID
10001 with a read-only root, no capabilities and its own memory and process limits, and it is not given the bot's
`.env`, so it never sees the Discord token. With `PET_PICTURE_IMAGE` empty it is not started.

If posts only show saved portraits, run `docker compose logs --tail 50 bot pet-picture`. A missing or stale
heartbeat means the bot cannot see a running renderer in the shared picture folder. If the renderer marked
a pet as failed, match the pet ID in the two logs to find the reason. When a set arrives after the wait period,
the bot updates the existing post.

## Settings

All settings are in `.env`; [.env.example](.env.example) describes each.

| Setting | Default | Meaning |
| --- | --- | --- |
| `DISCORD_BOT_TOKEN` | required | The bot's token. |
| `DISCORD_CHANNEL_ID` | required | The channel to post in. |
| `REHOMING_HOST_DIR` | required | The game server's rehoming folder on the host (used by `compose.yaml`). |
| `POLL_SECONDS` | `5` | How often the folder is looked at. |
| `POST_EXISTING` | `false` | Whether pets already waiting at the bot's first start are posted. |
| `ATTACH_PICTURE` | `true` | Upload the pet's saved picture with its message. |
| `MAX_PET_BYTES` | `1048576` | The largest pet file read; a larger one is not posted. |
| `MAX_PETS` | `10000` | The most entries the bot scans in each folder, including folders populated by older servers. If either exceeds this size, the bot skips the scan. |
| `PICTURES_HOST_DIR` | empty | The renderer's folder of drawn pictures on the host (used by `compose.yaml`). Empty: no drawn pictures. Without Docker, set `PICTURES_DIR` to the folder instead. |
| `PICTURE_WAIT_SECONDS` | `60` | How long after its offer a new pet may wait for its drawn pictures while the renderer runs (0 to 600). |
| `PICTURE_BUTTONS` | `true` | Arrow buttons under the drawn pictures. `false` shows the drawn still alone. |
| `PET_PICTURE_IMAGE` | empty | The picture renderer's image, run by `compose.yaml` beside the bot. Empty: the renderer is not started. |
| `COMPOSE_PROFILES` | `${PET_PICTURE_IMAGE:+pictures}` | Switches the renderer on when `PET_PICTURE_IMAGE` is set. |
| `GAME_NETWORK` | `reframed_backend` | The game server's internal Docker network, which the renderer joins. |
| `PET_PICTURE_BUNDLE_URL` | `http://app:8081/api/native-application/` | The game server on that network, from which the renderer fetches the game's files. |

## Behaviour

- One message for each offer. The bot's record (`pets.json` in the `state` volume) holds, for every pet stored on the
  server, its message's ID and what the message shows; it survives restarts. A pet is forgotten once its file is gone
  and its message was edited.
- Pets are posted in the order they were offered. When Discord does not take a message or an edit (no connection, a
  rate limit, a wrong token or channel), the reason is logged and the same work is done on the next look; nothing is
  skipped. After a rate limit the bot first waits as long as Discord asks, at most a minute.
- A message that was deleted in Discord is not edited and not posted again: the bot tries once, is told that the
  message is unknown, and forgets the pet.
- A pet is taken as gone only when two scans in a row miss its file, because a scan can miss a file the server is
  renaming at that moment. When a folder cannot be read at all, nothing is concluded about any pet.
- A file that does not read as a pet the server stored (damaged, too large, not a pet file) is not posted. The log
  says so once and the file is looked at again on every pass. An offer the server is still writing has another name
  and is not looked at until it is complete.
- Every post carries a nonce made from the pet's ID. Discord answers a repeated nonce with the message it already
  has, for a few minutes. So when a message was posted but could not be recorded (the state volume was full, the
  container was stopped at that moment), posting it again creates no second message within that time. While the bot
  keeps running it remembers the message anyway and records it as soon as it can. A duplicate remains possible only
  when the bot is stopped with an unrecorded post and starts again more than a few minutes later.
- A `pets.json` that is damaged stops the start with a message instead of being replaced: starting from nothing
  could post waiting pets a second time.
- The token is never logged, and neither are pet names: the log names a pet by the server's ID.
- With picture buttons, a press is acted on only when it comes from the bot's channel, from a pet that still waits,
  from that pet's own message, and asks for a picture its current set has. Nothing else a press carries is used, and
  nothing a person typed is ever shown. A rate limit met while answering presses is waited out by the part of the
  bot that answers them, and posting and editing pets go on meanwhile.
- The connection to Discord's gateway is made again whenever it ends, sooner after one that lasted and later after
  each one that failed quickly, up to five minutes. When Discord refuses the token, the API version or the intents,
  the bot says so in its log and stops answering presses, and posting goes on. It starts a new session only while
  Discord allows comfortably more of them (about 1000 a day), since going beyond that would make Discord reset the
  token.

## Development

The bot is Python with no dependencies outside the standard library. Its connection to Discord's gateway uses a
small websocket client written for it ([rehome_bot/gateway.py](rehome_bot/gateway.py)), so that the image stays the
interpreter and the package.

```sh
python -m unittest discover -s tests -t .
docker build -t reframed-rehome-bot .
```

The tests make a rehoming folder as the game server keeps one, with pet files built from the parts of the format the
bot reads, and a renderer's folder as the renderer writes one. They stand in for Discord, and for its gateway on a
fake socket with a clock of their own. They need no token, no network and no game files.

Pushes to `main` publish `ghcr.io/petzreframed/reframed-rehome-bot:main`; a tag `v…` publishes that tag and `latest`
(see [.github/workflows/build.yml](.github/workflows/build.yml)).
