param(
    [Parameter(Mandatory)][long] $Hwnd,
    [Parameter(Mandatory)][int] $ExpectedPid,
    [Parameter(Mandatory)][string] $ExpectedExecutable,
    [Parameter(Mandatory)][ValidateSet('Watch Window', 'Selection')][string] $HeadingName,
    [switch] $InvokeClose
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$process = Get-Process -Id $ExpectedPid
if ($process.Path -ine $ExpectedExecutable) {
    throw 'The process no longer belongs to this validation build.'
}
$window = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
if ($null -eq $window -or $window.Current.ProcessId -ne $ExpectedPid) {
    throw 'The HWND no longer belongs to the expected process.'
}

function Find-NamedControl($ControlType, [string] $Name) {
    $type = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $ControlType)
    $label = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $Name)
    $condition = [System.Windows.Automation.AndCondition]::new($type, $label)
    $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
}

$headings = @(Find-NamedControl ([System.Windows.Automation.ControlType]::Text) $HeadingName)
$buttons = @(Find-NamedControl ([System.Windows.Automation.ControlType]::Button) 'Close')
$matchesInHeader = @(
    foreach ($heading in $headings) {
        $row = $heading.Current.BoundingRectangle
        if ($heading.Current.IsOffscreen -or $row.IsEmpty -or $row.Height -le 0) { continue }
        foreach ($button in $buttons) {
            $rect = $button.Current.BoundingRectangle
            if ($button.Current.IsOffscreen -or $rect.IsEmpty -or $rect.Height -le 0) { continue }
            $centerDistance = [Math]::Abs(($row.Y + $row.Height / 2) - ($rect.Y + $rect.Height / 2))
            if ($rect.Left -ge $row.Right -and $centerDistance -le $row.Height) { $button }
        }
    }
)
$action = $false
if ($InvokeClose) {
    if ($HeadingName -ne 'Selection' -or $matchesInHeader.Count -ne 1 -or
        -not $matchesInHeader[0].Current.IsEnabled) {
        throw 'Refusing to invoke anything other than one enabled Close control in the Selection pane.'
    }
    $pattern = $matchesInHeader[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $pattern.Invoke()
    $action = $true
}
[ordered]@{
    hwnd = ('0x{0:x}' -f $Hwnd)
    process_id = $ExpectedPid
    heading = $HeadingName
    visible_header_close_count = $matchesInHeader.Count
    action = if ($action) { 'Invoke' } else { $null }
} | ConvertTo-Json -Compress
