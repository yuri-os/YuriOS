# Getting started

Start with text on your own computer. You can try voice later, without changing
companions or starting the conversation over.

## 1. Install

**Already have a packaged copy?** Follow the instructions for the
[Windows installer](installation.md#the-installer), [macOS app](installation.md#the-macos-app)
or [Linux AppImage](installation.md#the-linux-appimage). Launch YuriOS and it will open
the switchboard in your browser. If startup takes longer than 1.5 seconds,
a small window shows progress. You can hide it while you wait.
If startup fails, follow the advice in the window and choose **Try again**.
If the browser won’t open and YuriOS is running, **Quit YuriOS** lets you stop
it for everyone on this computer. **Keep running** cancels that request.
Choose **Preview support report** to [review diagnostics](troubleshooting.md#asking-for-help)
even when the switchboard won’t open.

### Installing from source

If a package isn't available for your computer, use a checkout. On Linux or macOS, run
the installer from the YuriOS folder.

```bash
cd YuriOS
./install.sh
```

On Windows, double-click `install.bat` in the checkout. It offers to set up WSL and Ubuntu,
then runs the installer inside Ubuntu. See [Windows](installation.md#windows).

The script installs the local runtime, memory, tools, text chat and voice. For a smaller
text-only install, see [installation options](installation.md#options).

Open the dashboard from the tray to sign in. Without a tray, run
`yurios pair --url http://localhost:8768` in a private terminal and follow the link.
For WSL, run it inside Ubuntu. Keep the link, token and QR code private.

## 2. Give her a brain

A new installation waits for you to choose a language model. For local chat, choose
the **Recommended** YuriCore option on the first page. If YuriOS finds a compatible
file on this computer, choose **Use existing** to share disk space. Your conversations
and settings stay separate. You can also download a separate copy from Hugging Face.
You won't need an account or an API key.
**YuriCore Standard** (5.8 GB) uses less memory. **YuriCore Higher Precision**
(9.8 GB) uses more memory to retain finer detail.
Check the free space shown with each download. The amount needed includes a
safety margin. If you’re short, free up the amount shown and choose again.
A failed space check leaves your previous choice in place. Leave room for
the separate memory and voice downloads.
YuriCore is designed for uncensored roleplay and can produce mature content.

The page shows download progress. When YuriOS runs under its usual supervisor, the page
restarts it and reconnects automatically. You can close the tab during the download.
Leave YuriOS running and reopen the page to finish setup.
If the connection drops while saving the choice, **Check setup** looks for the
saved choice without sending your API key again.

If YuriOS closes during the download, open it again. It remembers your choice
and starts the unfinished file from the beginning. Check the switchboard for
progress. If the transfer fails, check your connection and free space, then
choose **Retry download** after the one-minute countdown. A retry also starts
the file from the beginning. You don't need to save the model again.
If YuriOS says a file didn't pass its safety check, it hasn't opened that file.
On this computer, **Discard and download again** asks for confirmation, then
checks a fresh copy. If it fails again, choose another model. You can also
review failed files under **House settings → Models → Downloaded models**. If you
discard one there that a character still uses, choose **Download again** when you
want it back. If YuriOS can’t read a previously refused file, check access to
the model folder and restart YuriOS. **Check for a new copy** asks the provider
for a replacement and may download the full model.
If you have another compatible copy, **Use existing** checks it and clears
the old download error without waiting for the countdown.
If loading the model takes several minutes, **Keep waiting** checks again without
restarting a second time. For other ways of starting YuriOS, follow the instructions on screen.

Choose **Other models and services** to use [another model or server](models.md). A hosted model can receive
conversation history and charge for background work while you're away.
If you prefer the terminal, run `yurios configure` followed by `yurios restart`.

## 3. Start a conversation

After setup, choose **Talk to Yuri** for the 3D room or **Text only** for a
simpler view. If you have several companions, choose a character on the
switchboard. You can also dismiss the invitation and come back later.
In the text room, choose **Start talking**. Expand **Startup details** if
you want to check which services are available.
In a new chat, try a suggested line or write your own. You can edit the
suggestion before you send it.

If a reply fails, check the message beside your question. If the connection
dropped, check whether your message arrived before choosing **Resend**.
Expand **Technical details** to see the original error.

YuriOS opens on the switchboard each time. After you receive a reply, look
for **Continue** on that character’s card to return in the same view.
This shortcut is remembered in this browser. It stores no message text.

The switchboard can ask what your companions should call you. A nickname is fine.
All companions on this installation share it. Choose **Skip for now** to leave
it blank for this tab. You can set or change your name later in House settings.

Select a character on the **switchboard** to enter her World. Leaving the room returns
you to the switchboard. Closing the browser leaves YuriOS running in the background.
To stop it for everyone, save your edits and choose **House settings → Overview →
Quit YuriOS**, then confirm **Quit for everyone?** on the computer running YuriOS.
Quitting interrupts active conversations and downloads. Your saved conversations
will still be there when you reopen YuriOS. On Windows and Linux, the tray icon
also offers **Stop YuriOS**.

To find your files on the computer running YuriOS, choose **House settings → Overview →
Your data → Open data folder**. Choose **Check storage** to see how much space your
model files, conversations, pictures and backups use.
You can see which copy is running and where it lives here, too.
To review the language models you downloaded, choose **House settings → Models →
Downloaded models → Show downloads**. Each entry shows its size and who uses it.
Before removing a model, switch any companions that use it to another model and
restart YuriOS. Removing a shared file here leaves the other copy working.
See [storage and removal](installation.md#where-the-program-ends-and-her-data-begins).
For a portable copy, use [Download backup](characters.md#snapshots-backups-and-restoring).

![The character switchboard](img/switchboard.png)

The switchboard also lets you **Import** a character card for review or **Create character**
in the [card studio](characters.md#the-card-studio). If you're upgrading from 0.1,
see [what happens to your existing files](characters.md#migrating-from-01).

## 4. The first ten minutes

Choose a character and click **Enter**. If her World is asleep, click **Start & Enter**.
Type a message in the chat column. Try “What could we do together?” If you prefer
a simpler view, open her [text room](bodies.md#the-text-room--no-body).

To hear a reply, click its speaker button. The first [voice](voice.md) download is
about 470 MB. To speak to her, click **start listening** and allow microphone access.
You can type and listen without giving her access to your microphone.

![Her World in the browser: Yuri in a Lakeside Cottage, one of the other homes](img/browser-mode.png)

Once you see her reply, leave the room and enter again with the same character.
Look for your last exchange. You can pick up the conversation there.

Here are three things to try next.

- Ask “Remind me to stretch in five minutes.” Check **Inner Life → Now** for the
  timer. Leave YuriOS running while you wait.
- Open [Memory](memory.md) to see where a remembered detail came from or correct
  a preference.
- In **Files**, choose **Add document** on the shelf and add a short text file.
  After she's read it, ask a question about it and check the source in her reply.

## 5. Where to go next

- Check background activity, plans and timers → [The mind](mind.md)
- Find terminal commands and diagnostics → [Command line](cli.md)
- Shorter replies, another reply, or plan something together → [In the room](conversation.md)
- Put her on your desktop instead of in a tab → [Bodies](bodies.md#desktop-mode)
- Give her a second body → [Bodies](bodies.md#live2d)
- Talk to her without a GPU → [Bodies](bodies.md#the-text-room--no-body)
- Let her take selfies → [Selfies](selfies.md)
- Reach her from your phone → [Channels](channels.md#telegram)
- Add a second companion → [Characters](characters.md)
- Import a card, or write one of your own → [The card studio](characters.md#the-card-studio)
- Turn a dial → [Configuration](configuration.md)
- Let her search and read the web → [Tools](tools.md#web_search-read_page-and-research), and
  [what that can cost](README.md#experimental--and-it-can-spend) first if she's on a metered API
