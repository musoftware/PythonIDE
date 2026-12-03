# .NET Protection QA

`radide/dotnet_protect_qa.py` (logic) + `radide/features/dotnet_protect_qa.py` (**Tools > .NET Protection
QA...**). A QA tool for a .NET protection / obfuscation tool **the user runs themselves on their own
assembly** - not a deobfuscator. It never attempts to defeat, bypass or weaken any protection, of this tool or
any other, and it never parses .NET metadata tables, so it cannot recover original code, decrypt strings, or
reverse renaming. It only:

1. optionally **runs the user's own protector CLI** on a target assembly the user points it at (`dotnet
   <cli>.dll -i <input> -o <folder> -p <profile> -v`, or the published `.exe` directly) - nothing else is
   started and nothing is downloaded;
2. reads the protector's own printed **"Obfuscation Summary & Metrics"** block (self-reported pass counts,
   clearly marked "self-reported" in the report - not independently checked);
3. checks a handful of facts that are **true regardless of how the rest of the file was renamed**, because the
   protected program's own correctness depends on them:
   - P/Invoke import names (`IsDebuggerPresent`, `CheckRemoteDebuggerPresent`, `NtQueryInformationProcess` from
     `kernel32.dll` / `ntdll.dll`) - a native entry point name can never be renamed, so finding all three
     together is real evidence of an anti-debug guard, regardless of the managed symbol names around it;
   - the BCL attribute name `SuppressIldasmAttribute` (anti-ILDASM / protection metadata) - again a reference
     to a BCL type the renamer does not control;
   - whether the file is still a managed .NET assembly, IL-only, strong-name signed (`IMAGE_COR20_HEADER`,
     read directly from the PE - no .NET metadata table is parsed);
4. when the user also supplies the **original** file: how much of its readable text and of its application
   identifiers still appear verbatim in the protected file (plain byte-level survival rates - an
   approximation, since the metadata `#Strings` / `#US` heaps are not parsed, so a few coincidental substring
   matches are possible; the rate is the signal, not any single match);
5. reads `<output>.symbols.json` when present (the protector's own obfuscated-to-original name map) only to
   report how many entries it holds, with a reminder to keep that file private.

A **randomised per-build marker is not searched for**: CsharpObfuscator's anti-tamper stamp and VM key-binding
box use a fresh random 128-bit marker on every run (by design - a fixed marker would be a much weaker check),
so an outside tool cannot locate it in the shipped file; those two passes are reported only through the
tool's own self-reported counts.

## Dialog

**Run the protector now**: protector CLI (`.exe` or `.dll`, run through `dotnet`), profile (easy / medium /
hard), target assembly. **Analyse files I already have**: a protected file, optionally its original and its
`*.symbols.json` (found automatically next to the protected file when not given). Either way, a table of
checks (name, pass / warn / fail / info, evidence) with self-reported rows marked as such; Save Report writes
it as text.

## Tests

`samples/Tests/DotNetProtectQA/check_dotnet_protect_qa.py` - pure, no `dotnet` needed: the summary parser, the
byte-level checks on small synthetic fixtures, and the PE32 / COR20 reader against a hand-built minimal PE
file. The checks were first validated in the session that wrote this module against a real build of the
user's own protector (profiles easy / medium / hard); that external project is not part of this repository.
