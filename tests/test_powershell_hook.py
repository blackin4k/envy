"""Integration and edge-case tests for PowerShell hook."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from envy.shells.powershell import get_powershell_hook
from tests.test_resolver import make_dummy_pe


def _powershell_test_env() -> dict[str, str]:
    """Return an isolated environment for PowerShell subprocess tests.

    Clears any venv active in the parent runner (so Envy's manual-activation
    guard doesn't skip the tests) and unsets PYTHONUTF8/PYTHONIOENCODING so
    Windows default console encoding behavior is exercised.
    """
    env = os.environ.copy()
    for key in (
        "VIRTUAL_ENV",
        "VIRTUAL_ENV_PROMPT",
        "VIRTUAL_ENV_DISABLE_PROMPT",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
    ):
        env.pop(key, None)
    return env


class TestPowerShellHook(unittest.TestCase):
    def test_hook_generation_contains_key_contracts(self):
        hook = get_powershell_hook(envy_bin="C:\\custom\\envy.exe")
        self.assertIn("C:\\custom\\envy.exe", hook)
        self.assertIn("$global:__envy_prompt_old = $function:prompt", hook)
        self.assertIn("& $global:__envy_prompt_old", hook)
        self.assertIn("function global:__envy_hook", hook)
        self.assertIn("function global:prompt", hook)
        self.assertIn("$global:ENVY_MANAGED_VENV", hook)
        self.assertIn("$global:ENVY_DEACTIVATED_DIR", hook)
        self.assertIn("$global:ENVY_FAILED_DIR", hook)
        self.assertIn("$global:LASTEXITCODE = $origLastExitCode", hook)
        self.assertIn("Activate.ps1", hook)
        self.assertIn('"envy: venv loaded"', hook)
        self.assertIn('"envy: venv unloaded"', hook)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_notifications(self):
        """Test minimal activation/deactivation notifications in PowerShell."""
        pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("powershell executable not found")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            proj_a = base / "projA"
            proj_b = base / "projB"
            no_venv = base / "no_venv"

            proj_a.mkdir()
            proj_b.mkdir()
            no_venv.mkdir()

            scripts_a = proj_a / ".venv" / "Scripts"
            scripts_b = proj_b / ".venv" / "Scripts"
            scripts_a.mkdir(parents=True)
            scripts_b.mkdir(parents=True)

            dummy_pe = make_dummy_pe()
            (scripts_a / "python.exe").write_bytes(dummy_pe)
            (scripts_b / "python.exe").write_bytes(dummy_pe)

            activate_template = """
function global:deactivate ([switch]$NonDestructive) {
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    if (-not $NonDestructive) {
        Remove-Item -Path function:deactivate
    }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__VENV_DIR__"
"""
            (scripts_a / "Activate.ps1").write_text(activate_template.replace("__VENV_DIR__", str(proj_a / ".venv")), encoding="utf-8")
            (scripts_b / "Activate.ps1").write_text(activate_template.replace("__VENV_DIR__", str(proj_b / ".venv")), encoding="utf-8")

            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"

            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8")

            test_script = f"""
$ErrorActionPreference = 'Stop'
function global:prompt {{ 'PS> ' }}
. '{hook_file}'

function Capture-PromptOutput([scriptblock]$action) {{
    $out = & $action
    if ($out -is [System.Array]) {{
        $out = $out -join "`n"
    }}
    return ([string]$out).Trim()
}}

# 1. Start in no_venv -> no notification (returns exact baseline prompt)
Set-Location '{no_venv}'
$n0 = Capture-PromptOutput {{ prompt }}
if ($n0 -ne 'PS>') {{ throw "Expected baseline prompt in no_venv, got: $n0" }}

# 2. First activation in projA -> prompt output includes 'envy: venv loaded' and venv prefix
Set-Location '{proj_a}'
$n1 = Capture-PromptOutput {{ prompt }}
if (-not $n1.StartsWith("envy: venv loaded")) {{
    throw "Expected 'envy: venv loaded' prefix, got: $n1"
}}
if (-not $n1.EndsWith("(.venv) PS>")) {{
    throw "Expected prompt to preserve chained '(.venv) PS>', got: $n1"
}}

# 3. Repeated prompt in projA -> no notification (returns exact baseline prompt with prefix)
$n2 = Capture-PromptOutput {{ prompt }}
if ($n2 -ne '(.venv) PS>') {{
    throw "Expected '(.venv) PS>' on repeated prompt, got: $n2"
}}

# 4. Switching directly from projA to projB -> prints 'envy: venv unloaded' then 'envy: venv loaded'
Set-Location '{proj_b}'
$n3 = (Capture-PromptOutput {{ prompt }}) -split "`r?`n"
if ($n3.Length -lt 3 -or $n3[0] -ne 'envy: venv unloaded' -or $n3[1] -ne 'envy: venv loaded' -or $n3[2] -ne '(.venv) PS>') {{
    throw "Expected unload and load followed by (.venv) PS> on project switch, got: $($n3 -join ' | ')"
}}

# 5. Leaving projB to no_venv -> prints 'envy: venv unloaded' followed by PS>
Set-Location '{no_venv}'
$n4 = (Capture-PromptOutput {{ prompt }}) -split "`r?`n"
if ($n4.Length -ne 2 -or $n4[0] -ne 'envy: venv unloaded' -or $n4[1] -ne 'envy: venv loaded' -and $n4[1] -ne 'PS>') {{
    throw "Expected 'envy: venv unloaded' followed by PS>, got: $($n4 -join ' | ')"
}}

# 6. Manual activation -> not reported as envy-managed (no notifications)
$env:VIRTUAL_ENV = 'C:\\mock\\manual'
Set-Location '{proj_a}'
$n5 = Capture-PromptOutput {{ prompt }}
if ($n5 -ne 'PS>') {{
    throw "Expected baseline prompt for manually activated venv, got: $n5"
}}
Remove-Item env:VIRTUAL_ENV

Write-Output "ALL_POWERSHELL_NOTIFICATION_TESTS_PASSED"
"""
            test_file = base / "run_notif_test.ps1"
            test_file.write_text(test_script, encoding="utf-8")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )

            self.assertEqual(res.returncode, 0, f"PS failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_POWERSHELL_NOTIFICATION_TESTS_PASSED", res.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_lifecycle_execution(self):
        """Execute the PowerShell hook in a real PowerShell subprocess to verify lifecycle."""
        pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("powershell executable not found")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            proj_a = base / "projA"
            proj_b = base / "projB"
            no_venv = base / "no_venv"

            proj_a.mkdir()
            proj_b.mkdir()
            no_venv.mkdir()

            scripts_a = proj_a / ".venv" / "Scripts"
            scripts_b = proj_b / ".venv" / "Scripts"
            scripts_a.mkdir(parents=True)
            scripts_b.mkdir(parents=True)

            dummy_pe = make_dummy_pe()
            (scripts_a / "python.exe").write_bytes(dummy_pe)
            (scripts_b / "python.exe").write_bytes(dummy_pe)

            # Create mock Activate.ps1 for A and B with accurate PATH tracking
            activate_template = """
function global:deactivate ([switch]$NonDestructive) {
    if (Test-Path Function:_OLD_VIRTUAL_PROMPT) {
        Copy-Item -Path Function:_OLD_VIRTUAL_PROMPT -Destination Function:prompt
        Remove-Item -Path Function:_OLD_VIRTUAL_PROMPT
    }
    if (Test-Path Env:_OLD_VIRTUAL_PATH) {
        $Env:PATH = $Env:_OLD_VIRTUAL_PATH
        Remove-Item Env:_OLD_VIRTUAL_PATH
    }
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    if (-not $NonDestructive) {
        Remove-Item -Path function:deactivate
    }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__VENV_DIR__"
$Env:_OLD_VIRTUAL_PATH = $Env:PATH
$Env:PATH = "__BIN_DIR__;$Env:PATH"
"""
            (scripts_a / "Activate.ps1").write_text(
                activate_template.replace("__VENV_DIR__", str(proj_a / ".venv")).replace("__BIN_DIR__", str(scripts_a)),
                encoding="utf-8",
            )
            (scripts_b / "Activate.ps1").write_text(
                activate_template.replace("__VENV_DIR__", str(proj_b / ".venv")).replace("__BIN_DIR__", str(scripts_b)),
                encoding="utf-8",
            )

            # Locate envy binary
            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"

            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8")

            # PS script to test all lifecycles
            test_script = f"""
$ErrorActionPreference = 'Stop'

# Initial baseline prompt
function global:prompt {{ 'PS> ' }}

# Load envy hook
. '{hook_file}'

# 1. Start in directory with no environment
Set-Location '{no_venv}'
$origPath = $env:PATH
$null = prompt
if ($env:VIRTUAL_ENV) {{ throw "Expected no VIRTUAL_ENV in no_venv" }}

# 2. Navigate to projA -> should auto-activate projA venv and update PATH
Set-Location '{proj_a}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_a / ".venv"}') {{
    throw "Expected VIRTUAL_ENV to be projA, got: $env:VIRTUAL_ENV"
}}
if (-not $env:PATH.StartsWith('{scripts_a}')) {{
    throw "Expected PATH to start with projA scripts dir"
}}

# 3. Repeated prompt in projA -> idempotency check
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_a / ".venv"}') {{
    throw "Expected VIRTUAL_ENV to remain projA on repeat prompt"
}}

# 4. Navigate directly to projB -> should deactivate projA and activate projB cleanly
Set-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "Expected VIRTUAL_ENV to switch to projB, got: $env:VIRTUAL_ENV"
}}
if (-not $env:PATH.StartsWith('{scripts_b}')) {{
    throw "Expected PATH to start with projB scripts dir"
}}
if ($env:PATH.Contains('{scripts_a}')) {{
    throw "projA path was leaked into projB PATH!"
}}

# 5. Navigate to no_venv -> should deactivate managed venv and restore exact original PATH
Set-Location '{no_venv}'
$null = prompt
if ($env:VIRTUAL_ENV) {{
    throw "Expected VIRTUAL_ENV to be cleared in no_venv, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "Expected ENVY_MANAGED_VENV to be null, got: $global:ENVY_MANAGED_VENV"
}}
if ($env:PATH -ne $origPath) {{
    throw "PATH was not restored to exact original after leaving projects!"
}}

# 6. Manual activation protection:
$manualVenv = 'C:\\MockManualVenv'
$env:VIRTUAL_ENV = $manualVenv
Set-Location '{no_venv}'
$null = prompt
if ($env:VIRTUAL_ENV -ne $manualVenv) {{
    throw "Manual venv was deactivated in no_venv!"
}}
Set-Location '{proj_a}'
$null = prompt
if ($env:VIRTUAL_ENV -ne $manualVenv) {{
    throw "Manual venv was overridden in projA!"
}}
Remove-Item env:VIRTUAL_ENV

# 7. Explicit deactivation test:
Set-Location '{proj_a}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_a / ".venv"}') {{
    throw "Expected auto-activation in projA"
}}
deactivate
if ($env:VIRTUAL_ENV) {{ throw "Failed to manually deactivate" }}

# Next prompt in projA -> envy should NOT reactivate immediately
$null = prompt
if ($env:VIRTUAL_ENV) {{
    throw "Envy reactivated immediately after user called deactivate!"
}}

# Navigating away and back should re-enable auto-activation
Set-Location '{no_venv}'
$null = prompt
Set-Location '{proj_a}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_a / ".venv"}') {{
    throw "Expected reactivation after re-entering projA"
}}

Write-Output "ALL_POWERSHELL_LIFECYCLE_TESTS_PASSED"
"""
            test_file = base / "run_test.ps1"
            test_file.write_text(test_script, encoding="utf-8")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )

            self.assertEqual(res.returncode, 0, f"PS failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_POWERSHELL_LIFECYCLE_TESTS_PASSED", res.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_edge_cases(self):
        """Test prompt engine compatibility, exit code preservation, broken scripts, and nested projects."""
        pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("powershell executable not found")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()

            # Create nested project structure: parent/child/sub
            parent_dir = base / "parent"
            child_dir = parent_dir / "child"
            sibling_dir = parent_dir / "sibling"
            broken_dir = base / "broken"

            parent_dir.mkdir()
            child_dir.mkdir()
            sibling_dir.mkdir()
            broken_dir.mkdir()

            p_scripts = parent_dir / ".venv" / "Scripts"
            c_scripts = child_dir / ".venv" / "Scripts"
            b_scripts = broken_dir / ".venv" / "Scripts"
            p_scripts.mkdir(parents=True)
            c_scripts.mkdir(parents=True)
            b_scripts.mkdir(parents=True)

            dummy_pe = make_dummy_pe()
            (p_scripts / "python.exe").write_bytes(dummy_pe)
            (c_scripts / "python.exe").write_bytes(dummy_pe)
            (b_scripts / "python.exe").write_bytes(dummy_pe)

            simple_activate = """
function global:deactivate ([switch]$NonDestructive) {
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    if (-not $NonDestructive) { Remove-Item -Path function:deactivate }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__DIR__"
"""
            (p_scripts / "Activate.ps1").write_text(simple_activate.replace("__DIR__", str(parent_dir / ".venv")), encoding="utf-8")
            (c_scripts / "Activate.ps1").write_text(simple_activate.replace("__DIR__", str(child_dir / ".venv")), encoding="utf-8")
            # Broken Activate.ps1 throws syntax error
            (b_scripts / "Activate.ps1").write_text('throw "Intentional activation failure in test"', encoding="utf-8")

            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"

            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8")

            edge_test_script = f"""
$ErrorActionPreference = 'Stop'

# Test 1: Starship / Oh My Posh $LASTEXITCODE preservation
$global:capturedExitCode = $null
function global:prompt {{
    $global:capturedExitCode = $LASTEXITCODE
    'PS> '
}}

. '{hook_file}'

# Trigger an exit code 42
powershell -Command 'exit 42'
$null = prompt
if ($global:capturedExitCode -ne 42) {{
    throw "Expected prompt to preserve LASTEXITCODE=42, but saw: $global:capturedExitCode"
}}

# Test 2: Nested project hierarchy transitions
Set-Location '{parent_dir}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{parent_dir / ".venv"}') {{
    throw "Failed to activate parent venv"
}}

# Sibling folder has no direct venv -> should resolve parent venv without reactivation
Set-Location '{sibling_dir}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{parent_dir / ".venv"}') {{
    throw "Sibling folder did not retain parent venv"
}}

# Child folder has its own venv -> should switch to child venv
Set-Location '{child_dir}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{child_dir / ".venv"}') {{
    throw "Failed to activate child venv"
}}

# Return to parent folder -> should switch back to parent venv
Set-Location '{parent_dir}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{parent_dir / ".venv"}') {{
    throw "Failed to reactivate parent venv"
}}

# Test 3: Broken Activate.ps1 does not crash prompt or loop endlessly
Set-Location '{broken_dir}'
$null = prompt  # Should log warning, but not throw terminating error
if ($env:VIRTUAL_ENV) {{
    throw "Broken venv should not have set VIRTUAL_ENV"
}}
if ($null -eq $global:ENVY_FAILED_DIR) {{
    throw "Failed directory was not recorded"
}}
# Second prompt in broken dir should not re-attempt throwing
$null = prompt

# Test 4: Switching from valid parent into a child project with an invalid environment
$corruptedChild = Join-Path '{parent_dir}' 'corrupted_child'
$corrScripts = Join-Path $corruptedChild '.venv/Scripts'
New-Item -ItemType Directory -Path $corrScripts -Force | Out-Null
New-Item -ItemType File -Path (Join-Path $corrScripts 'Activate.ps1') -Force | Out-Null
New-Item -ItemType File -Path (Join-Path $corrScripts 'python.exe') -Force | Out-Null # 0 bytes

# Re-activate parent
Set-Location '{parent_dir}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{parent_dir / ".venv"}') {{
    throw "Failed to re-activate parent venv before corrupted child test"
}}

# Enter corrupted child: must deactivate parent and not activate child
Set-Location $corruptedChild
$null = prompt
if ($env:VIRTUAL_ENV) {{
    throw "Expected VIRTUAL_ENV to be unset in corrupted child, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "Expected ENVY_MANAGED_VENV to be unset in corrupted child, got: $global:ENVY_MANAGED_VENV"
}}

# Return to parent: must restore parent venv
Set-Location '{parent_dir}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{parent_dir / ".venv"}') {{
    throw "Failed to re-activate parent venv after returning from corrupted child"
}}

Write-Output "ALL_EDGE_CASE_TESTS_PASSED"
"""
            edge_test_file = base / "run_edge_test.ps1"
            edge_test_file.write_text(edge_test_script, encoding="utf-8")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(edge_test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )

            self.assertEqual(res.returncode, 0, f"Edge tests failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_EDGE_CASE_TESTS_PASSED", res.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_resolver_diagnostic_visibility(self):
        """Verify resolver diagnostics visibility, idempotency, and clean stdout in PowerShell."""
        pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("powershell executable not found")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()

            valid_proj = base / "valid_proj"
            invalid_interp_proj = base / "invalid_interp_proj"
            missing_act_proj = base / "missing_act_proj"
            parent_proj = base / "parent_proj"
            broken_child = parent_proj / "broken_child"
            no_venv = base / "no_venv"

            for d in (valid_proj, invalid_interp_proj, missing_act_proj, parent_proj, broken_child, no_venv):
                d.mkdir(parents=True, exist_ok=True)

            simple_activate = """
function global:deactivate ([switch]$NonDestructive) {
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    if (-not $NonDestructive) { Remove-Item -Path function:deactivate -ErrorAction SilentlyContinue }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__DIR__"
"""
            dummy_pe = make_dummy_pe()

            def setup_ps_venv(proj_dir, valid_exe=True, has_act=True):
                scripts = proj_dir / ".venv" / "Scripts"
                scripts.mkdir(parents=True, exist_ok=True)
                if has_act:
                    (scripts / "Activate.ps1").write_text(simple_activate.replace("__DIR__", str(proj_dir / ".venv")), encoding="utf-8")
                if valid_exe:
                    (scripts / "python.exe").write_bytes(dummy_pe)
                else:
                    (scripts / "python.exe").touch()

            # 1. Valid project
            setup_ps_venv(valid_proj, valid_exe=True, has_act=True)
            # 2. Invalid interpreter: 0-byte python.exe
            setup_ps_venv(invalid_interp_proj, valid_exe=False, has_act=True)
            # 3. Missing activation script
            setup_ps_venv(missing_act_proj, valid_exe=True, has_act=False)
            # 4. Parent project with broken child
            setup_ps_venv(parent_proj, valid_exe=True, has_act=True)
            setup_ps_venv(broken_child, valid_exe=False, has_act=True)

            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"

            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8")

            diag_test_script = f"""
$ErrorActionPreference = 'Stop'

function global:prompt {{ 'PS> ' }}
. '{hook_file}'

$outFile = '{base / "out.txt"}'
$errFile = '{base / "err.txt"}'

function Run-Prompt {{
    Clear-Content $outFile -ErrorAction SilentlyContinue
    Clear-Content $errFile -ErrorAction SilentlyContinue

    # Execute prompt capturing stdout and stderr separately
    $promptOutput = (prompt 2> $errFile)
    [System.IO.File]::WriteAllText($outFile, "$promptOutput")
}}

function Read-Out {{
    if (Test-Path $outFile) {{
        $t = (Get-Content $outFile -Raw)
        if ($null -ne $t) {{ return $t.Trim() }}
    }}
    return ""
}}

function Read-Err {{
    if (Test-Path $errFile) {{
        $t = (Get-Content $errFile -Raw)
        if ($null -ne $t) {{ return $t.Trim() }}
    }}
    return ""
}}

# --- 1. Entering valid project ---
Set-Location '{valid_proj}'
Run-Prompt
$out1 = Read-Out
$err1 = Read-Err
if ($env:VIRTUAL_ENV -ne '{valid_proj / ".venv"}') {{
    throw "Expected VIRTUAL_ENV to be valid_proj, got: $env:VIRTUAL_ENV"
}}
if ($out1 -notlike "*envy: venv loaded*") {{
    throw "Expected 'envy: venv loaded' in prompt output, got: $out1"
}}
if ($err1) {{
    throw "Expected no stderr diagnostics for valid environment, got: $err1"
}}

# --- 2. Entering invalid interpreter project ---
Set-Location '{invalid_interp_proj}'
Run-Prompt
$out2 = Read-Out
$err2 = Read-Err
if ($env:VIRTUAL_ENV) {{
    throw "Expected VIRTUAL_ENV to be unset for invalid interpreter, got: $env:VIRTUAL_ENV"
}}
if ($out2 -notlike "*envy: venv unloaded*") {{
    throw "Expected previous venv unloaded in prompt output, got: $out2"
}}
if ($err2 -notlike "*envy: error:*" -or $err2 -notlike "*empty*") {{
    throw "Expected 'empty' diagnostic on stderr, got: $err2"
}}

# --- 3. Repeated prompt in broken project -> NO repeated diagnostics ---
Run-Prompt
$out3 = Read-Out
$err3 = Read-Err
if ($err3) {{
    throw "Expected no repeat diagnostic on repeat prompt, got: $err3"
}}
if ($out3 -like "*envy:*") {{
    throw "Expected no repeated notifications on repeat prompt, got: $out3"
}}

# --- 4. Entering missing activation script project ---
Set-Location '{missing_act_proj}'
Run-Prompt
$err4 = Read-Err
if ($env:VIRTUAL_ENV) {{
    throw "Expected VIRTUAL_ENV to be unset for missing activation script"
}}
if ($err4 -notlike "*envy: error:*" -or $err4 -notlike "*activation script*") {{
    throw "Expected missing activation script diagnostic on stderr, got: $err4"
}}

# --- 5. Switching from valid parent into broken child ---
Set-Location '{parent_proj}'
Run-Prompt
if ($env:VIRTUAL_ENV -ne '{parent_proj / ".venv"}') {{
    throw "Expected parent venv activated"
}}

Set-Location '{broken_child}'
Run-Prompt
$out5 = Read-Out
$err5 = Read-Err
if ($env:VIRTUAL_ENV) {{
    throw "Expected VIRTUAL_ENV to be unset in broken child, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "Expected ENVY_MANAGED_VENV to be unset in broken child, got: $global:ENVY_MANAGED_VENV"
}}
if ($out5 -notlike "*envy: venv unloaded*") {{
    throw "Expected parent venv unloaded notification, got: $out5"
}}
if ($err5 -notlike "*envy: error:*" -or $err5 -notlike "*empty*") {{
    throw "Expected child diagnostic on stderr, got: $err5"
}}

# Repeated prompt in broken child -> no repeated diagnostic
Run-Prompt
$err5_repeat = Read-Err
if ($err5_repeat) {{
    throw "Expected no repeat diagnostic in broken child, got: $err5_repeat"
}}

# --- 6. Repairing the environment and re-entering the project ---
$repairedExe = Join-Path '{invalid_interp_proj / ".venv/Scripts"}' 'python.exe'
[System.IO.File]::WriteAllBytes($repairedExe, [System.IO.File]::ReadAllBytes('{valid_proj / ".venv/Scripts/python.exe"}'))

Set-Location '{no_venv}'
Run-Prompt

Set-Location '{invalid_interp_proj}'
Run-Prompt
$out6 = Read-Out
$err6 = Read-Err
if ($env:VIRTUAL_ENV -ne '{invalid_interp_proj / ".venv"}') {{
    throw "Expected repaired venv to be active, got: $env:VIRTUAL_ENV"
}}
if ($out6 -notlike "*envy: venv loaded*") {{
    throw "Expected 'envy: venv loaded' after repairing venv, got: $out6"
}}
if ($err6) {{
    throw "Expected NO stderr diagnostics after repairing venv, got: $err6"
}}

# --- 7. Verify ErrorActionPreference and LASTEXITCODE preservation ---
if ($ErrorActionPreference -ne 'Stop') {{
    throw "ErrorActionPreference was modified by hook, now: $ErrorActionPreference"
}}

powershell -Command 'exit 33'
Run-Prompt
if ($LASTEXITCODE -ne 33) {{
    throw "LASTEXITCODE was not preserved by prompt, got: $LASTEXITCODE"
}}

Write-Output "ALL_POWERSHELL_DIAGNOSTIC_VISIBILITY_TESTS_PASSED"
"""
            diag_test_file = base / "run_diag_test.ps1"
            diag_test_file.write_text(diag_test_script, encoding="utf-8")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(diag_test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )

            self.assertEqual(res.returncode, 0, f"Diag test failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_POWERSHELL_DIAGNOSTIC_VISIBILITY_TESTS_PASSED", res.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_lifecycle_reliability(self):
        """Verify activation failure recovery, rollback, environment deletion while active, and PATH stability."""
        pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("powershell executable not found")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            proj_a = base / "projA"
            proj_b = base / "projB"
            broken_proj = base / "brokenProj"
            no_venv = base / "no_venv"
            linux_only_proj = base / "linux_only"

            for d in (proj_a, proj_b, broken_proj, no_venv, linux_only_proj):
                d.mkdir()

            dummy_pe = make_dummy_pe()
            for p in (proj_a, proj_b, broken_proj):
                sdir = p / ".venv" / "Scripts"
                sdir.mkdir(parents=True)
                (sdir / "python.exe").write_bytes(dummy_pe)

            linux_bin = linux_only_proj / ".venv" / "bin"
            linux_bin.mkdir(parents=True)
            (linux_bin / "python").touch()
            (linux_bin / "activate").touch()

            valid_activate = """
function global:deactivate ([switch]$NonDestructive) {
    if (Test-Path Env:_OLD_VIRTUAL_PATH) {
        $Env:PATH = $Env:_OLD_VIRTUAL_PATH
        Remove-Item Env:_OLD_VIRTUAL_PATH
    }
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    if (-not $NonDestructive) {
        Remove-Item -Path function:deactivate
    }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__VENV_DIR__"
$Env:_OLD_VIRTUAL_PATH = $Env:PATH
$Env:PATH = "__BIN_DIR__;$Env:PATH"
"""
            (proj_a / ".venv" / "Scripts" / "Activate.ps1").write_text(
                valid_activate.replace("__VENV_DIR__", str(proj_a / ".venv")).replace("__BIN_DIR__", str(proj_a / ".venv" / "Scripts")),
                encoding="utf-8",
            )
            (proj_b / ".venv" / "Scripts" / "Activate.ps1").write_text(
                valid_activate.replace("__VENV_DIR__", str(proj_b / ".venv")).replace("__BIN_DIR__", str(proj_b / ".venv" / "Scripts")),
                encoding="utf-8",
            )

            # Broken Activate.ps1 modifies PATH and sets VIRTUAL_ENV, then throws halfway through
            failing_activate = """
$env:VIRTUAL_ENV = "__VENV_DIR__"
$Env:_OLD_VIRTUAL_PATH = $Env:PATH
$Env:PATH = "__BIN_DIR__;$Env:PATH"
throw "Simulated activation script crash halfway through"
"""
            (broken_proj / ".venv" / "Scripts" / "Activate.ps1").write_text(
                failing_activate.replace("__VENV_DIR__", str(broken_proj / ".venv")).replace("__BIN_DIR__", str(broken_proj / ".venv" / "Scripts")),
                encoding="utf-8",
            )

            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"

            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8")

            test_script = f"""
$ErrorActionPreference = 'Stop'
function global:prompt {{ 'PS> ' }}
. '{hook_file}'

$origPath = $env:PATH
Set-Location '{no_venv}'
$null = prompt

# --- 1. Activation failure recovery & rollback ---
Set-Location '{broken_proj}'
$out1 = [string](prompt)

if ($out1.Contains("envy: venv loaded")) {{
    throw "Should NOT report 'envy: venv loaded' when activation failed, got: $out1"
}}
if ($env:VIRTUAL_ENV) {{
    throw "VIRTUAL_ENV was not rolled back after activation failure, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "ENVY_MANAGED_VENV was set after activation failure: $global:ENVY_MANAGED_VENV"
}}
if ($env:PATH -ne $origPath) {{
    throw "PATH was not rolled back to original after activation failure!`nNow: $env:PATH`nOrig: $origPath"
}}
if (Get-Command deactivate -CommandType Function -ErrorAction SilentlyContinue) {{
    throw "deactivate function was left behind after activation failure"
}}

# Repeated prompt in broken_proj -> no repeated crashes or loops
$out1_repeat = [string](prompt)
if ($env:VIRTUAL_ENV) {{ throw "VIRTUAL_ENV set on repeat in broken proj" }}

# --- 2. Repair broken_proj and re-enter -> succeeds ---
$repairActivate = @'
{valid_activate.replace("__VENV_DIR__", str(broken_proj / ".venv")).replace("__BIN_DIR__", str(broken_proj / ".venv" / "Scripts"))}
'@
Set-Content -Path '{broken_proj / ".venv" / "Scripts" / "Activate.ps1"}' -Value $repairActivate

Set-Location '{no_venv}'
$null = prompt
Set-Location '{broken_proj}'
$out2 = [string](prompt)
if (-not $out2.Contains("envy: venv loaded")) {{
    throw "Repaired environment was not loaded on re-entry, got: $out2"
}}
if ($env:VIRTUAL_ENV -ne '{broken_proj / ".venv"}') {{
    throw "Repaired environment VIRTUAL_ENV not set, got: $env:VIRTUAL_ENV"
}}

# --- 3. Switch from valid environment to a broken environment ---
Set-Location '{proj_a}'
$out3 = [string](prompt)
if (-not $out3.Contains("envy: venv loaded")) {{
    throw "projA not loaded, got: $out3"
}}

# Make broken_proj failing again
$failActivateAgain = @'
{failing_activate.replace("__VENV_DIR__", str(broken_proj / ".venv")).replace("__BIN_DIR__", str(broken_proj / ".venv" / "Scripts"))}
'@
Set-Content -Path '{broken_proj / ".venv" / "Scripts" / "Activate.ps1"}' -Value $failActivateAgain

Set-Location '{broken_proj}'
$out4 = [string](prompt)
if (-not $out4.Contains("envy: venv unloaded")) {{
    throw "projA was not unloaded when switching to broken project, got: $out4"
}}
if ($out4.Contains("envy: venv loaded")) {{
    throw "broken project reported as loaded, got: $out4"
}}
if ($env:VIRTUAL_ENV) {{
    throw "VIRTUAL_ENV not empty after switching to broken project: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "ENVY_MANAGED_VENV not empty after switching to broken project: $global:ENVY_MANAGED_VENV"
}}
if ($env:PATH -ne $origPath) {{
    throw "PATH not restored after switching to broken project"
}}

# --- 4. Active .venv directory deleted while inside project ---
Set-Location '{proj_a}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_a / ".venv"}') {{
    throw "projA failed to activate"
}}
Remove-Item -Recurse -Force '{proj_a / ".venv"}'
$out5 = [string](prompt)
if (-not $out5.Contains("envy: venv unloaded")) {{
    throw "Expected 'envy: venv unloaded' after deleting .venv, got: $out5"
}}
if ($env:VIRTUAL_ENV) {{
    throw "VIRTUAL_ENV was not cleared after .venv was deleted, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "ENVY_MANAGED_VENV was not cleared after .venv was deleted, got: $global:ENVY_MANAGED_VENV"
}}
if ($env:PATH -ne $origPath) {{
    throw "PATH was not restored to original after deleting active .venv"
}}

# --- 5. Active interpreter deleted while inside project ---
Set-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "projB failed to activate"
}}
Remove-Item -Force '{proj_b / ".venv" / "Scripts" / "python.exe"}'
$out6 = [string](prompt)
if (-not $out6.Contains("envy: venv unloaded")) {{
    throw "Expected 'envy: venv unloaded' after deleting interpreter, got: $out6"
}}
if ($env:VIRTUAL_ENV) {{
    throw "VIRTUAL_ENV was not cleared after interpreter was deleted, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "ENVY_MANAGED_VENV was not cleared after interpreter was deleted, got: $global:ENVY_MANAGED_VENV"
}}

# --- 6. Active activation script deleted while inside project ---
# Recreate interpreter for projB first
[System.IO.File]::WriteAllBytes('{proj_b / ".venv" / "Scripts" / "python.exe"}', [System.Convert]::FromBase64String('{__import__("base64").b64encode(dummy_pe).decode("ascii")}'))

Set-Location '{no_venv}'
$null = prompt
Set-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "projB failed to activate before deleting Activate.ps1"
}}
Remove-Item -Force '{proj_b / ".venv" / "Scripts" / "Activate.ps1"}'
$out6b = [string](prompt)
if (-not $out6b.Contains("envy: venv unloaded")) {{
    throw "Expected 'envy: venv unloaded' after deleting Activate.ps1, got: $out6b"
}}
if ($env:VIRTUAL_ENV) {{
    throw "VIRTUAL_ENV was not cleared after Activate.ps1 was deleted, got: $env:VIRTUAL_ENV"
}}
if ($global:ENVY_MANAGED_VENV) {{
    throw "ENVY_MANAGED_VENV was not cleared after Activate.ps1 was deleted, got: $global:ENVY_MANAGED_VENV"
}}

# --- 7. Function preservation: pre-existing deactivate function exact restoration ---
function global:deactivate {{ 'CUSTOM_DEACTIVATE_ACTIVE' }}

# Case A: Failing activation preserves pre-existing deactivate function
Set-Location '{no_venv}'
$null = prompt
Set-Location '{broken_proj}'
$null = prompt
$postFailDeact = (deactivate)
if ($postFailDeact -ne 'CUSTOM_DEACTIVATE_ACTIVE') {{
    throw "Pre-existing deactivate function was lost after activation failure! Got: $postFailDeact"
}}

# Re-create valid Activate.ps1 for projB
$recreateActivateB = @'
{valid_activate.replace("__VENV_DIR__", str(proj_b / ".venv")).replace("__BIN_DIR__", str(proj_b / ".venv" / "Scripts"))}
'@
Set-Content -Path '{proj_b / ".venv" / "Scripts" / "Activate.ps1"}' -Value $recreateActivateB

# Case B: Successful activation and subsequent deactivation restores original deactivate function
Set-Location '{no_venv}'
$null = prompt
Set-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "projB failed to activate in function preservation test"
}}
Set-Location '{no_venv}'
$null = prompt
$postUnloadDeact = (deactivate)
if ($postUnloadDeact -ne 'CUSTOM_DEACTIVATE_ACTIVE') {{
    throw "Pre-existing deactivate function was lost after managed venv unloaded! Got: $postUnloadDeact"
}}

# Case C: Explicit manual deactivation restores original deactivate function
Set-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "projB failed to activate for manual deactivation test"
}}
deactivate
$null = prompt
$postManualDeact = (deactivate)
if ($postManualDeact -ne 'CUSTOM_DEACTIVATE_ACTIVE') {{
    throw "Pre-existing deactivate function was lost after manual deactivation! Got: $postManualDeact"
}}
# Sticky deactivation: should NOT reactivate on repeat in same directory
$null = prompt
if ($env:VIRTUAL_ENV) {{
    throw "Envy reactivated immediately after manual deactivation in same dir!"
}}

# Case D: Re-entering project after manual deactivation re-activates, and subsequent unload preserves original function
Set-Location '{no_venv}'
$null = prompt
Set-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "projB failed to re-activate after re-entry!"
}}
Set-Location '{no_venv}'
$null = prompt
$postReenterDeact = (deactivate)
if ($postReenterDeact -ne 'CUSTOM_DEACTIVATE_ACTIVE') {{
    throw "Pre-existing deactivate function was lost after re-entry activation/unload! Got: $postReenterDeact"
}}
Remove-Item function:deactivate -ErrorAction SilentlyContinue

# --- 9. PowerShell rejecting a Linux-only environment health check ---
Set-Location '{linux_only_proj}'
$null = prompt
if ($env:VIRTUAL_ENV -or $global:ENVY_MANAGED_VENV) {{
    throw "PowerShell hook accepted a Linux-only environment!"
}}

# --- 10. Repeated activation/deactivation cycles: PATH stability ---
# Recreate interpreter for projB
[System.IO.File]::WriteAllBytes('{proj_b / ".venv" / "Scripts" / "python.exe"}', [System.Convert]::FromBase64String('{__import__("base64").b64encode(dummy_pe).decode("ascii")}'))

Set-Location '{no_venv}'
$null = prompt
$preLoopPath = $env:PATH

for ($i = 0; $i -lt 10; $i++) {{
    Set-Location '{proj_b}'
    $null = prompt
    Set-Location '{no_venv}'
    $null = prompt
}}

if ($env:PATH -ne $preLoopPath) {{
    throw "PATH accumulated duplicate entries during 10 activation/deactivation cycles!`nInitial: $preLoopPath`nFinal: $env:PATH"
}}

Write-Output "ALL_POWERSHELL_LIFECYCLE_RELIABILITY_TESTS_PASSED"
"""
            test_file = base / "run_lifecycle_test.ps1"
            test_file.write_text(test_script, encoding="utf-8")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )

            self.assertEqual(res.returncode, 0, f"Lifecycle reliability test failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_POWERSHELL_LIFECYCLE_RELIABILITY_TESTS_PASSED", res.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_stage_c_compatibility(self):
        """Verify PowerShell re-sourcing resilience, Push/Pop-Location, array prompt, and Unicode navigation."""
        pwsh = shutil.which("powershell.exe") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("powershell executable not found")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            proj_a = base / "projA"
            proj_b = base / "projB"
            unicode_proj = base / "proj_ünicöde_🎉"
            no_venv = base / "no_venv"

            for d in (proj_a, proj_b, unicode_proj, no_venv):
                d.mkdir(parents=True, exist_ok=True)

            dummy_pe = make_dummy_pe()
            act_ps1 = """
function global:deactivate ([switch]$NonDestructive) {
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    if (-not $NonDestructive) { Remove-Item -Path function:deactivate }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__DIR__"
"""
            for p in (proj_a, proj_b, unicode_proj):
                s = p / ".venv" / "Scripts"
                s.mkdir(parents=True, exist_ok=True)
                (s / "python.exe").write_bytes(dummy_pe)
                (s / "Activate.ps1").write_text(act_ps1.replace("__DIR__", str(p / ".venv")), encoding="utf-8-sig")

            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"
            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8-sig")

            test_script = f"""
$ErrorActionPreference = 'Stop'
Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue

# --- 1. Array / multiline prompt output ---
function global:prompt {{
    return @("PROMPT_LINE1", "PROMPT_LINE2", "PS> ")
}}
. '{hook_file}'

Set-Location '{proj_a}'
$pOut1 = (prompt)
if ($pOut1 -notlike "*envy: venv loaded*") {{
    throw "Notification not found in array prompt output: $pOut1"
}}
if ($pOut1 -notlike "*PROMPT_LINE1*PROMPT_LINE2*PS> *") {{
    throw "Array prompt lines were not joined correctly: $pOut1"
}}

# --- 2. Re-sourcing resilience while managed environment is active ---
. '{hook_file}'
if ($global:ENVY_MANAGED_VENV -ne '{proj_a / ".venv"}') {{
    throw "Managed venv was discarded on re-source! Got: $global:ENVY_MANAGED_VENV"
}}
# Re-sourcing 5 times in a row -> no duplicate wrappers or duplicate notifications
for ($i = 0; $i -lt 5; $i++) {{
    . '{hook_file}'
}}
$pOutRepeat = (prompt)
if ($pOutRepeat -like "*envy: venv loaded*") {{
    throw "Spurious notification on repeat prompt after re-sourcing: $pOutRepeat"
}}
if ($pOutRepeat -ne "(.venv) PROMPT_LINE1`nPROMPT_LINE2`nPS> ") {{
    throw "Duplicate prompt output detected after re-sourcing! Got: '$pOutRepeat'"
}}

# --- 3. Manual activation protection across re-sourcing ---
Set-Location '{no_venv}'
$null = prompt
if ($global:ENVY_MANAGED_VENV) {{ throw "Managed venv not cleared in no_venv" }}

$env:VIRTUAL_ENV = "C:\\MockManualVenv"
. '{hook_file}'
if ($global:ENVY_MANAGED_VENV) {{
    throw "Claimed ownership of manual venv! $global:ENVY_MANAGED_VENV"
}}
Remove-Item env:VIRTUAL_ENV

# --- 4. Push-Location and Pop-Location ---
Push-Location '{proj_b}'
$pOut2 = (prompt)
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "Push-Location to projB failed: $env:VIRTUAL_ENV"
}}
if ($pOut2 -notlike "*envy: venv loaded*") {{
    throw "Expected loaded notif on Push-Location, got: $pOut2"
}}

Pop-Location
$pOut3 = (prompt)
if ($env:VIRTUAL_ENV) {{
    throw "Expected VIRTUAL_ENV to be empty after popping to no_venv: $env:VIRTUAL_ENV"
}}

# Push-Location from projA to projB and Pop back to projA
Set-Location '{proj_a}'
$null = prompt
Push-Location '{proj_b}'
$null = prompt
if ($env:VIRTUAL_ENV -ne '{proj_b / ".venv"}') {{
    throw "Push-Location to projB failed"
}}
Pop-Location
$pPopA = (prompt)
if ($env:VIRTUAL_ENV -ne '{proj_a / ".venv"}') {{
    throw "Pop-Location to projA failed: $env:VIRTUAL_ENV"
}}

# --- 5. Unicode directory navigation (including under cp437 OutputEncoding) ---
$origOutEnc = [Console]::OutputEncoding
try {{
    [Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(437)
    Set-Location -LiteralPath '{unicode_proj}'
    $pOutUni = (prompt)
    if ([Console]::OutputEncoding.CodePage -ne 437) {{
        throw "Hook did not restore OutputEncoding! Expected 437, got $([Console]::OutputEncoding.CodePage)"
    }}
}} finally {{
    [Console]::OutputEncoding = $origOutEnc
}}
if ($env:VIRTUAL_ENV -ne '{unicode_proj / ".venv"}') {{
    throw "Navigation to Unicode project failed: $env:VIRTUAL_ENV"
}}
if ($pOutUni -notlike "*envy: venv loaded*") {{
    throw "Expected loaded notif in Unicode project, got: $pOutUni"
}}

Set-Location '{no_venv}'
$pOutLeaveUni = (prompt)
if ($env:VIRTUAL_ENV) {{
    throw "Failed to deactivate leaving Unicode project: $env:VIRTUAL_ENV"
}}
if ($pOutLeaveUni -notlike "*envy: venv unloaded*") {{
    throw "Expected unloaded notif leaving Unicode project, got: $pOutLeaveUni"
}}

Write-Output "ALL_POWERSHELL_STAGE_C_TESTS_PASSED"
"""
            test_file = base / "run_stage_c_test.ps1"
            test_file.write_text(test_script, encoding="utf-8-sig")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )

            self.assertEqual(res.returncode, 0, f"Stage C test failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_POWERSHELL_STAGE_C_TESTS_PASSED", res.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell tests require Windows")
    def test_powershell_virtualenv_prompt_prefix_lifecycle(self):
        """Verify prompt prefixing on activation, updating on switch, restoration on exit,
        custom prompt preservation, repeated switching, manual activation, and cleanup in PowerShell.
        """
        pwsh = shutil.which("powershell.exe") or "powershell.exe"
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir).resolve()
            proj_a = base / "proj_a"
            proj_b = base / "proj_b"
            proj_fail = base / "proj_fail"
            no_venv = base / "no_venv"

            proj_a.mkdir()
            proj_b.mkdir()
            proj_fail.mkdir()
            no_venv.mkdir()

            scripts_a = proj_a / ".venv" / "Scripts"
            scripts_b = proj_b / "venv" / "Scripts"
            scripts_fail = proj_fail / ".venv" / "Scripts"

            scripts_a.mkdir(parents=True)
            scripts_b.mkdir(parents=True)
            scripts_fail.mkdir(parents=True)

            dummy_pe = make_dummy_pe()
            (scripts_a / "python.exe").write_bytes(dummy_pe)
            (scripts_b / "python.exe").write_bytes(dummy_pe)
            (scripts_fail / "python.exe").write_bytes(dummy_pe)

            activate_template = """
function global:deactivate ([switch]$NonDestructive) {
    if (Test-Path Function:_OLD_VIRTUAL_PROMPT) {
        Copy-Item -Path Function:_OLD_VIRTUAL_PROMPT -Destination Function:prompt
        Remove-Item -Path Function:_OLD_VIRTUAL_PROMPT
    }
    if (Test-Path Env:_OLD_VIRTUAL_PATH) {
        $Env:PATH = $Env:_OLD_VIRTUAL_PATH
        Remove-Item Env:_OLD_VIRTUAL_PATH
    }
    Remove-Item env:VIRTUAL_ENV -ErrorAction SilentlyContinue
    Remove-Item env:VIRTUAL_ENV_PROMPT -ErrorAction SilentlyContinue
    if (-not $NonDestructive) {
        Remove-Item -Path function:deactivate
    }
}
deactivate -nondestructive
$env:VIRTUAL_ENV = "__VENV_DIR__"
$env:VIRTUAL_ENV_PROMPT = "__PROMPT_NAME__"
$Env:_OLD_VIRTUAL_PATH = $Env:PATH
$Env:PATH = "__BIN_DIR__;$Env:PATH"
"""
            (scripts_a / "Activate.ps1").write_text(
                activate_template.replace("__VENV_DIR__", str(proj_a / ".venv"))
                .replace("__PROMPT_NAME__", ".venv")
                .replace("__BIN_DIR__", str(scripts_a)),
                encoding="utf-8",
            )
            (scripts_b / "Activate.ps1").write_text(
                activate_template.replace("__VENV_DIR__", str(proj_b / "venv"))
                .replace("__PROMPT_NAME__", "venv")
                .replace("__BIN_DIR__", str(scripts_b)),
                encoding="utf-8",
            )

            # Broken activate that fails halfway through
            (scripts_fail / "Activate.ps1").write_text(
                "throw 'broken activate script'",
                encoding="utf-8",
            )

            sibling_envy = Path(sys.executable).parent / "envy.exe"
            envy_bin = str(sibling_envy) if sibling_envy.is_file() else "envy"

            hook_code = get_powershell_hook(envy_bin=envy_bin)
            hook_file = base / "envy_hook.ps1"
            hook_file.write_text(hook_code, encoding="utf-8")

            test_script = f"""
$ErrorActionPreference = 'Stop'

# Define custom prompt returning a string
function global:prompt {{ 'MY_CUSTOM_PS> ' }}

. '{hook_file}'

function Capture-PromptOutput([scriptblock]$action) {{
    $out = & $action
    if ($out -is [System.Array]) {{
        $out = $out -join "`n"
    }}
    return ([string]$out).Trim()
}}

# 1. Custom baseline prompt preservation in no_venv
Set-Location '{no_venv}'
$p0 = Capture-PromptOutput {{ prompt }}
if ($p0 -ne 'MY_CUSTOM_PS>') {{
    throw "Expected baseline prompt in no_venv, got: $p0"
}}

# 2. Activation displays standard prompt prefix (.venv)
Set-Location '{proj_a}'
$p1 = Capture-PromptOutput {{ prompt }}
if (-not $p1.EndsWith("(.venv) MY_CUSTOM_PS>")) {{
    throw "Expected '(.venv) MY_CUSTOM_PS>' in proj_a, got: $p1"
}}

# Repeated prompt retains prefix and does not duplicate
$p1_rep = Capture-PromptOutput {{ prompt }}
if ($p1_rep -ne '(.venv) MY_CUSTOM_PS>') {{
    throw "Repeated prompt duplicated or lost prefix: $p1_rep"
}}

# 3. Switching between environments updates prefix to newly activated environment
Set-Location '{proj_b}'
$p2 = (Capture-PromptOutput {{ prompt }}) -split "`r?`n"
if ($p2[-1] -ne '(venv) MY_CUSTOM_PS>') {{
    throw "Expected '(venv) MY_CUSTOM_PS>' in proj_b, got: $($p2 -join ' | ')"
}}

# 4. Repeated initialization does not duplicate prompt prefix
for ($i = 0; $i -lt 5; $i++) {{
    . '{hook_file}'
}}
$p2_resourced = Capture-PromptOutput {{ prompt }}
if ($p2_resourced -ne '(venv) MY_CUSTOM_PS>') {{
    throw "Re-sourcing hook duplicated prefix in proj_b: got: '$p2_resourced'"
}}

# 5. Switching back to proj_a updates prefix correctly
Set-Location '{proj_a}'
$p3 = (Capture-PromptOutput {{ prompt }}) -split "`r?`n"
if ($p3[-1] -ne '(.venv) MY_CUSTOM_PS>') {{
    throw "Switch back to proj_a failed: got: $($p3 -join ' | ')"
}}

# 6. Leaving all managed environments restores exact original prompt
Set-Location '{no_venv}'
$p4 = (Capture-PromptOutput {{ prompt }}) -split "`r?`n"
if ($p4[-1] -ne 'MY_CUSTOM_PS>') {{
    throw "Prompt not restored after leaving managed environments: got: $($p4 -join ' | ')"
}}

# 7. Does not interfere with manually activated environments
$env:VIRTUAL_ENV = 'C:\\mock\\manual'
Set-Location '{proj_a}'
$p5 = Capture-PromptOutput {{ prompt }}
if ($p5 -ne 'MY_CUSTOM_PS>') {{
    throw "Interfered with manually activated environment: got: $p5"
}}
Remove-Item env:VIRTUAL_ENV

# 8. Activation failure rollback restores prompt cleanly without prefix
Set-Location '{no_venv}'
$null = prompt
Set-Location '{proj_fail}'
$p6 = (prompt 2>$null)
if ($p6 -like "*(.venv)*") {{
    throw "Failed activation left venv prefix in prompt: $p6"
}}

# 9. Respects user VIRTUAL_ENV_DISABLE_PROMPT=1
$env:VIRTUAL_ENV_DISABLE_PROMPT = 1
Set-Location '{proj_a}'
$p7 = (Capture-PromptOutput {{ prompt }}) -split "`r?`n"
if ($p7[-1] -ne 'MY_CUSTOM_PS>') {{
    throw "Expected VIRTUAL_ENV_DISABLE_PROMPT to suppress prefix, got: $($p7 -join ' | ')"
}}
Remove-Item env:VIRTUAL_ENV_DISABLE_PROMPT

Write-Output "ALL_POWERSHELL_PROMPT_PREFIX_TESTS_PASSED"
"""
            test_file = base / "run_prompt_prefix_test.ps1"
            test_file.write_text(test_script, encoding="utf-8")

            res = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(test_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_powershell_test_env(),
            )
            self.assertEqual(res.returncode, 0, f"PS failed with stderr: {res.stderr}\nstdout: {res.stdout}")
            self.assertIn("ALL_POWERSHELL_PROMPT_PREFIX_TESTS_PASSED", res.stdout)


if __name__ == "__main__":
    unittest.main()
