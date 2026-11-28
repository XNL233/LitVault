param([string]$InitialDirectory)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms

$owner = New-Object System.Windows.Forms.Form
$owner.ShowInTaskbar = $false
$owner.TopMost = $true
$picker = New-Object System.Windows.Forms.FolderBrowserDialog
try {
    $picker.Description = 'Select the LitVault data folder'
    $picker.ShowNewFolderButton = $true
    if ($InitialDirectory -and (Test-Path -LiteralPath $InitialDirectory -PathType Container)) {
        $picker.SelectedPath = $InitialDirectory
    }
    # Use a topmost owner so the dialog appears in front of the browser.
    $null = $owner.Handle
    if ($picker.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($picker.SelectedPath)
    }
}
finally {
    $picker.Dispose()
    $owner.Dispose()
}
