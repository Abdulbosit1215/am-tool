"""Native Windows toast notification helper with NotifyIcon balloon fallback."""

from __future__ import annotations

import os
import subprocess
import sys


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def send_alert_toast(
    title: str,
    message: str,
    severity: str = "warning",
    dry_run: bool = False,
) -> dict[str, object]:
    if dry_run or os.environ.get("AM_TOOL_DISABLE_TOAST", "").strip() == "1":
        return {"sent": False, "suppressed": True, "title": title, "message": message, "severity": severity}

    if sys.platform != "win32":
        return {"sent": False, "suppressed": False, "error": "Windows toast notifications require win32"}

    prefix = "[CRITICAL] " if severity == "critical" else "[ALERT] "
    safe_title = _xml_escape(f"AM-TOOL // {prefix}{title}"[:120])
    safe_msg = _xml_escape(message[:240])
    ps_title = safe_title.replace("'", "''")
    ps_msg = safe_msg.replace("'", "''")

    script = f"""
$ErrorActionPreference = 'Stop'
try {{
  [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
  [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
  $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
  $xml.LoadXml('<toast><visual><binding template="ToastText02"><text id="1">{ps_title}</text><text id="2">{ps_msg}</text></binding></visual></toast>')
  $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
  $appId = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe'
  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
  Write-Output 'winrt_toast'
}} catch {{
  Add-Type -AssemblyName System.Windows.Forms
  Add-Type -AssemblyName System.Drawing
  $ni = New-Object System.Windows.Forms.NotifyIcon
  $ni.Icon = [System.Drawing.SystemIcons]::{'Error' if severity == 'critical' else 'Warning'}
  $ni.Visible = $true
  $ni.ShowBalloonTip(7000, '{ps_title}', '{ps_msg}', [System.Windows.Forms.ToolTipIcon]::{'Error' if severity == 'critical' else 'Warning'})
  Start-Sleep -Milliseconds 1500
  $ni.Dispose()
  Write-Output 'balloon_fallback'
}}
"""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-Command", script],
            capture_output=True,
            text=True,
            timeout=12,
        )
        return {
            "sent": proc.returncode == 0,
            "method": proc.stdout.strip() or "powershell",
            "title": title,
            "message": message,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"sent": False, "error": str(exc), "title": title, "message": message}
