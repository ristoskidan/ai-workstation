"""Translate a direct administrator request into a GUI-only PolicyKit command."""

from pathlib import Path
import shlex
import shutil


WRAPPERS = {'sudo', 'pkexec'}
SYSTEM_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin'
PKEXEC = '/usr/bin/pkexec'
SUDO_GUI_RULE = (
    'Ko izrecno naročena naloga zahteva skrbniški program, najprej pojasni namen in uporabi '
    'strukturirani klic run_command z argv, ki se začne s sudo, na primer '
    '{"argv":["sudo","/usr/bin/true"]}. Workstation pokaže točen klic za potrditev in nato '
    'odpre sistemsko okno PolicyKit. Uporabnik geslo vnese samo v tisto okno. Nikoli ne sprejemaj '
    'gesla, ne uporabljaj sudo -S in ne zaganjaj skrbniške lupine. Če odobritev ni dana, ni '
    'na voljo ali je preklicana, povej izid in zahteve ne ponovi samodejno. Po uspehu preveri dejanski rezultat.'
)


def privileged_command(name: str, arguments: dict) -> list[str] | None:
    if name == 'run_command':
        argv = arguments['argv']
    elif name == 'run_shell':
        script = arguments['script']
        lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ''
        try:
            first = lexer.get_token()
        except ValueError:
            return None
        if first == lexer.eof or Path(first).name not in WRAPPERS:
            return None
        argv = [first, *lexer]
        if '\n' in script.strip() or any(word and set(word) <= set('();<>|&') for word in argv):
            raise ValueError('Skrbniški klic z lupinskimi operatorji razdeli na ločene klice run_command.')
    else:
        return None
    if Path(argv[0]).name not in WRAPPERS:
        return None

    command = argv[1:]
    if Path(argv[0]).name == 'pkexec' and command[:1] == ['--disable-internal-agent']:
        command = command[1:]
    if command[:1] == ['--']:
        command = command[1:]
    if not command or command[0].startswith('-'):
        raise ValueError('Uporabi sudo PROGRAM ARGUMENTI. Možnosti sudo in alternativni uporabniki niso podprti.')
    program = command[0]
    candidate = program if Path(program).is_absolute() else shutil.which(program, path=SYSTEM_PATH)
    if not candidate or not Path(candidate).is_absolute():
        raise ValueError('Skrbniški program mora biti nameščen v sistemski poti.')
    try:
        target = Path(candidate).resolve(strict=True)
        protected = target.is_file() and target.stat().st_mode & 0o111 and all(
            entry.stat().st_uid == 0 and not entry.stat().st_mode & 0o022 for entry in (target, *target.parents))
    except (OSError, RuntimeError):
        protected = False
    if not protected:
        raise ValueError('Izberi izvršljiv program v sistemski mapi, ki je v lasti skrbnika.')
    if target.name in WRAPPERS | {'bash', 'dash', 'sh', 'zsh', 'fish', 'env', 'su', 'doas'}:
        raise ValueError('Za skrbniške pravice izberi neposreden program brez dodatne lupine ali posrednika.')
    return [str(target), *command[1:]]
