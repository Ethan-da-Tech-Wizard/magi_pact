/*
 * =============================================================================
 * MAGI_1 - OPEN-SOURCE YARA THREAT DETECTION RULESET
 * =============================================================================
 * PROGRAM:       magi_1/security/magi_rules.yar
 * PROGRAMMER:    Magi Pact Open Contributors
 * LAST MODIFIED: 2026-12-04
 * PURPOSE:       YARA ruleset tailored for multi-human AI collaboration rooms.
 *                Detects disguised binary executables, download-and-execute
 *                droppers, reverse shell indicators, and credential harvesting
 *                references dropped into shared room directories.
 * =============================================================================
 */

rule Magi_Disguised_Executable_ELF
{
    meta:
        description = "Detects ELF executable binaries dropped into collaboration room directories"
        author = "Magi Pact Open Contributors"
        severity = "high"
        category = "disguised_executable"
    strings:
        $elf_magic = { 7F 45 4C 46 }
    condition:
        $elf_magic at 0
}

rule Magi_Disguised_Executable_PE
{
    meta:
        description = "Detects Windows PE executable binaries dropped into collaboration room directories"
        author = "Magi Pact Open Contributors"
        severity = "high"
        category = "disguised_executable"
    strings:
        $mz_magic = { 4D 5A }
        $pe_sig = { 50 45 00 00 }
    condition:
        $mz_magic at 0 and $pe_sig in (0..4096)
}

rule Magi_Download_And_Execute
{
    meta:
        description = "Detects piped remote shell execution or encoded PowerShell dropper commands"
        author = "Magi Pact Open Contributors"
        severity = "high"
        category = "dropper"
    strings:
        $curl_pipe = /curl\s+[^\r\n|]{1,256}\|\s*(ba)?sh\b/i
        $wget_pipe = /wget\s+[^\r\n|]{1,256}\|\s*(ba)?sh\b/i
        $ps_enc = /powershell(\.exe)?\s+[^\r\n]{0,128}-(e|ec|enc|encodedcommand)\b/i
    condition:
        any of them
}

rule Magi_Reverse_Shell_Indicator
{
    meta:
        description = "Detects common Unix reverse shell indicators in room artifacts"
        author = "Magi Pact Open Contributors"
        severity = "critical"
        category = "reverse_shell"
    strings:
        $dev_tcp = "/dev/tcp/" ascii nocase
        $nc_exec = /nc(at)?\s+[^\r\n]{0,64}-e\s+\/bin\//i
        $bash_rev = /bash\s+-i\s+>&\s*\/dev\/tcp\//i
    condition:
        any of them
}

rule Magi_Credential_Harvest_Indicator
{
    meta:
        description = "Detects references to sensitive host credential files in room artifacts"
        author = "Magi Pact Open Contributors"
        severity = "high"
        category = "credential_harvest"
    strings:
        $ssh_rsa = "~/.ssh/id_rsa" ascii nocase
        $ssh_ed25519 = "~/.ssh/id_ed25519" ascii nocase
        $etc_shadow = "/etc/shadow" ascii nocase
        $gh_hosts = ".config/gh/hosts.yml" ascii nocase
    condition:
        any of them
}
