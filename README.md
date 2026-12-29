# M18 Deck

Runs a Mirabox M18 stream dock without the vendor app. Sits in the tray, you set up your buttons in a window that looks like the actual deck.

I wanted to run mine without the vendor app, and have it switch by itself when I open a game. So here it is.

![the editor](docs/home.png)

No accounts, nothing to sign up for. Your screens and settings stay on your PC.

## install

Grab `M18-Deck-Setup.exe` from [releases](https://github.com/WrathPak/streamdock-m18/releases/latest) and run it. No admin needed.

- Windows will probably warn you because it isn't signed. Click More info, then Run anyway.
- Close or uninstall the vendor StreamDock app first. Only one program can use the deck at a time.
- Running a newer installer updates it and keeps your screens.

First run makes you a home screen, your apps and your installed games, most played first.

## what it does

- click a button, pick an app, game, website, shortcut, sound control or whatever. saves by itself
- screens switch when you open a game and switch back when you leave. finds games from Steam, Epic, GOG and Xbox on any drive
- more than 15 buttons? add a second page
- live buttons: clock, weather, volume, mic mute, what's playing, cpu, ram
- any button can change color when something happens: a new version is out, an app is open, you're muted, a certain time and more
- press and hold can do something different than press
- light strip color and brightness, per screen if you want
- ready made screens for Star Citizen, Path of Exile 2 and REAPER
- backups, undo, and you can send a screen to a friend as a file

![a game screen](docs/game.png)

![more screens](docs/screens.png)

The Star Citizen and Path of Exile 2 buttons are set to the binds I use, so change them if yours are different. PoE2 info comes from the game's log file, and every button press does one thing in game. No macros.

Got more than one PoE2 character? It works out which one you're on. If it can't tell it asks on the deck, just press your character. Got it wrong? Hold Level and pick the right one.

## fastrecord

Works with [fastrecord](https://github.com/WrathPak/fastrecord), my replay buffer. You get a button that shows how much is buffered and saves a clip when you hit it.

1. Click an empty button in M18 Deck and pick any button from the list, then open Advanced.
2. In fastrecord's settings, go to Phone and copy the Save clip address. Set Press to Web request and paste it in.
3. Copy the Token from the same page. Set Live display to FastRecord status and paste it in.

## home assistant

Put your address in `settings.json` under `home_assistant.url` and a long-lived token in `secrets/ha_token.txt`. Both go in `%LOCALAPPDATA%\M18 Deck`. Restart it and your lights, switches, sensors and scenes show up in the button list.

## make your own stuff

Drop a python file in `%LOCALAPPDATA%\M18 Deck\plugins` to add new actions and live buttons. There's an example at the top of [plugins.py](m18deck/plugins.py).

There's also a local api, docs are at `http://127.0.0.1:5560/docs` while it's running. It only listens on your own PC.

## run from source

Windows only. I use Python 3.14.

```
pip install -r requirements.txt
pythonw run.pyw
```

`python -m m18deck --demo` runs it without a deck. `python tools/build_app.py` builds the installer.

## known stuff

- only tested on the M18 with USB id `5548:1000`. if yours never connects, open an issue with your id
- I've only tested game detection with Steam. Epic, GOG and Xbox should work, open an issue if not
- weather comes from Open-Meteo and PoE2 prices from poe.ninja, so those buttons need internet
- it looks on GitHub for a new version twice a day and tells you if there is one. You can turn that off in settings

Not affiliated with Mirabox. USB protocol notes from [bidoofgoo/streamdock-m18](https://github.com/bidoofgoo/streamdock-m18).

## license

MIT
