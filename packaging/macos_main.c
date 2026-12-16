/* Minimal native launcher. Resolve the app at its installed location, including
 * paths containing spaces. Ignore external Python packages and environment. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>
#include <string.h>
#include <dlfcn.h>

extern int _NSGetExecutablePath(char *, uint32_t *);
#define CAPACITY 4096

int main(int argc, char *argv[]) {
    char executable[CAPACITY], absolute[CAPACITY], home[CAPACITY], library[CAPACITY], script[CAPACITY];
    uint32_t size = sizeof(executable);
    if (_NSGetExecutablePath(executable, &size) || !realpath(executable, absolute)) return 70;
    char *dir = strrchr(absolute, '/');
    if (!dir) return 70;
    *dir = '\0';
    if (snprintf(home, sizeof(home), "%s/../Resources/runtime", absolute) >= CAPACITY ||
        snprintf(library, sizeof(library), "%s/lib/libpython3.12.dylib", home) >= CAPACITY ||
        snprintf(script, sizeof(script), "%s/../Resources/app/mac_app.py", absolute) >= CAPACITY) return 70;
    void *python = dlopen(library, RTLD_NOW | RTLD_GLOBAL);
    if (!python) { fputs(dlerror(), stderr); return 70; }
    wchar_t *(*decode)(const char *, size_t *) = dlsym(python, "Py_DecodeLocale");
    void (*set_home)(const wchar_t *) = dlsym(python, "Py_SetPythonHome");
    int (*run)(int,char **) = dlsym(python, "Py_BytesMain");
    if (!decode || !set_home || !run) return 70;
    wchar_t *native_home = decode(home, NULL);
    if (!native_home) return 70;
    set_home(native_home);
    char *args[] = { executable, "-I", "-B", "-X", "utf8", script, NULL, NULL };
    int n = 6;
    if (argc == 2 && !strcmp(argv[1], "--self-test")) args[n++] = argv[1];
    return run(n, args);
}
