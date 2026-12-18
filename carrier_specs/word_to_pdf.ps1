param(
    [Parameter(Mandatory = $true)][string]$SourcePath,
    [Parameter(Mandatory = $true)][string]$PdfPath
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$word = $null
$document = $null
$updateLinks = $null
try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $updateLinks = $word.Options.UpdateLinksAtOpen
    $word.Options.UpdateLinksAtOpen = $false
    $confirmConversions = $false
    $readOnly = $true
    $addToRecentFiles = $false
    $document = $word.Documents.Open(
        [ref]$SourcePath, [ref]$confirmConversions, [ref]$readOnly, [ref]$addToRecentFiles
    )
    $document.ExportAsFixedFormat($PdfPath, 17)
} catch {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($_.Exception.Message + [Environment]::NewLine)
    $stream = [Console]::OpenStandardError()
    $stream.Write($bytes, 0, $bytes.Length)
    exit 1
} finally {
    try {
        if ($document) {
            $saveChanges = 0
            $document.Close([ref]$saveChanges)
        }
    } finally {
        if ($word) {
            try {
                if ($null -ne $updateLinks) {
                    $word.Options.UpdateLinksAtOpen = $updateLinks
                }
            } finally {
                $saveChanges = 0
                $word.Quit([ref]$saveChanges)
            }
        }
    }
}
