/*
 * YuriOS.app/Contents/MacOS/YuriOS — the app's entry point (SPEC §45.10).
 *
 * The `yurios` command, run from inside the bundle: what the AppImage's AppRun
 * does, as a program rather than a script, so its signature lives in the file
 * and survives an update's tar (a script's would sit in an extended attribute).
 *
 *   open -a YuriOS                          start her if needed, open the house
 *   YuriOS.app/Contents/MacOS/YuriOS status  any other `yurios` command
 *
 * The interpreter is the bundle's alone: no user site-packages, no outside
 * path, not the working directory, and no bytecode written into the bundle,
 * whose seal a changed file would break. Exported, so every Python the house
 * starts inherits it. The bundled git and Node are put on PATH by the build
 * file (`firstrun.environment`), as on Windows.
 */
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv)
{
    char exe[PATH_MAX], real[PATH_MAX], python[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || realpath(exe, real) == NULL) {
        fprintf(stderr, "YuriOS: can't find where this program is\n");
        return 70;
    }
    /* real is …/YuriOS.app/Contents/MacOS/YuriOS: up two to Contents. */
    for (int up = 0; up < 2; up++) {
        char *slash = strrchr(real, '/');
        if (slash == NULL || slash == real) {
            fprintf(stderr, "YuriOS: %s is not inside an app\n", exe);
            return 70;
        }
        *slash = '\0';
    }
    if (snprintf(python, sizeof python, "%s/Resources/python/bin/python3", real)
            >= (int)sizeof python) {
        fprintf(stderr, "YuriOS: the path to this program is too long\n");
        return 70;
    }

    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONSAFEPATH", "1", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    unsetenv("PYTHONHOME");
    unsetenv("PYTHONPATH");

    /* python3 -m yurios <args>, or `open` for a launch with none. Older macOS
     * passed Finder launches a -psn_… process serial number: never an argument. */
    char **args = calloc((size_t)argc + 4, sizeof *args);
    if (args == NULL)
        return 71;
    int n = 0;
    args[n++] = python;
    args[n++] = "-m";
    args[n++] = "yurios";
    for (int i = 1; i < argc; i++)
        if (strncmp(argv[i], "-psn_", 5) != 0)
            args[n++] = argv[i];
    if (n == 3)
        args[n++] = "open";
    args[n] = NULL;
    execv(python, args);
    perror(python);
    return 70;
}
