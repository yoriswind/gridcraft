param([Parameter(Mandatory)][string] $Directory)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework

function Write-Observation([string] $Name, $Value) {
    $path = Join-Path $Directory $Name
    [IO.File]::WriteAllText("$path.partial", ($Value | ConvertTo-Json -Compress))
    [IO.File]::Move("$path.partial", $path)
}

function New-Pane([string] $Heading, [int] $Left) {
    $window = [System.Windows.Window]::new()
    $window.Title = "UIA fixture: $Heading"
    $window.Width = 360
    $window.Height = 210
    $window.Left = $Left
    $window.Top = 55
    $window.WindowStartupLocation = 'Manual'

    $content = [System.Windows.Controls.StackPanel]::new()
    $content.Margin = [System.Windows.Thickness]::new(24, 40, 24, 12)
    $row = [System.Windows.Controls.StackPanel]::new()
    $row.Orientation = 'Horizontal'
    $title = [System.Windows.Controls.TextBlock]::new()
    $title.Text = $Heading
    $title.Width = 155
    $title.VerticalAlignment = 'Center'
    $close = [System.Windows.Controls.Button]::new()
    $close.Content = 'Close'
    $close.Width = 65
    $close.Height = 28
    [void]$row.Children.Add($title)
    [void]$row.Children.Add($close)
    [void]$content.Children.Add($row)

    $decoy = [System.Windows.Controls.Button]::new()
    $decoy.Content = 'Close'
    $decoy.Width = 65
    $decoy.Margin = [System.Windows.Thickness]::new(0, 35, 0, 0)
    $decoy.Add_Click({ Write-Observation 'decoy.json' @{ invoked = $true } })
    [void]$content.Children.Add($decoy)
    $window.Content = $content
    return [pscustomobject]@{ Window = $window; Header = $row; Close = $close }
}

$application = [System.Windows.Application]::new()
$application.ShutdownMode = 'OnExplicitShutdown'
$watch = New-Pane 'Watch Window' 32
$selection = New-Pane 'Selection' 430
$watch.Close.Add_Click({ Write-Observation 'watch-invoked.json' @{ invoked = $true } })
$selection.Close.Add_Click({
    $selection.Header.Visibility = 'Collapsed'
    Write-Observation 'selection-invoked.json' @{
        selection_hidden = $selection.Header.Visibility -eq 'Collapsed'
        watch_visible = $watch.Header.IsVisible
        both_windows_visible = $watch.Window.IsVisible -and $selection.Window.IsVisible
    }
})
$watch.Window.Show()
$selection.Window.Show()
$watchHandle = [System.Windows.Interop.WindowInteropHelper]::new($watch.Window).Handle.ToInt64()
$selectionHandle = [System.Windows.Interop.WindowInteropHelper]::new($selection.Window).Handle.ToInt64()
Write-Observation 'ready.json' @{ process_id = $PID; watch = ('0x{0:x}' -f $watchHandle); selection = ('0x{0:x}' -f $selectionHandle) }
[void]$application.Run()
