<#!
.SYNOPSIS
Builds Talven's flat, transparent application mark.

.DESCRIPTION
The mark is a black structural frame with a white guided T-path. The frame
stands for Talven's reliable local foundation; the path stands for a task
moving from intent through controlled actions to evidence. It is deliberately
two-dimensional, monochrome, and free of text so it remains legible at icon
sizes.
#>
[CmdletBinding()]
param(
    [string]$OutputPath = ""
)

Add-Type -AssemblyName System.Drawing

if (-not $OutputPath) {
    $OutputPath = Join-Path (Split-Path -Parent $PSCommandPath) "..\assets\talven-logo.png"
}
$output = [IO.Path]::GetFullPath($OutputPath)
$parent = [IO.Path]::GetDirectoryName($output)
[IO.Directory]::CreateDirectory($parent) | Out-Null

$size = 1024
$bitmap = [Drawing.Bitmap]::new($size, $size, [Drawing.Imaging.PixelFormat]::Format32bppArgb)
$graphics = [Drawing.Graphics]::FromImage($bitmap)
try {
    $graphics.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $graphics.Clear([Drawing.Color]::Transparent)

    # A stable, rounded black frame: flat, high-contrast, and recognizable.
    $black = [Drawing.SolidBrush]::new([Drawing.Color]::Black)
    $frame = [Drawing.Drawing2D.GraphicsPath]::new()
    $frame.AddArc(128, 128, 768, 768, 32, 296)
    $frame.CloseFigure()
    $graphics.FillPath($black, $frame)

    # White, intentionally geometric T-path. Its open upper arms communicate
    # branching choices; its vertical route resolves into one verified path.
    $white = [Drawing.SolidBrush]::new([Drawing.Color]::White)
    $path = [Drawing.Drawing2D.GraphicsPath]::new()
    $path.AddPolygon([Drawing.Point[]]@(
        [Drawing.Point]::new(270, 338),
        [Drawing.Point]::new(754, 338),
        [Drawing.Point]::new(754, 466),
        [Drawing.Point]::new(578, 466),
        [Drawing.Point]::new(578, 722),
        [Drawing.Point]::new(446, 722),
        [Drawing.Point]::new(446, 466),
        [Drawing.Point]::new(270, 466)
    ))
    $graphics.FillPath($white, $path)

    # The bottom node is a deliberate completion/evidence point.
    $graphics.FillEllipse($white, 414, 704, 196, 196)
}
finally {
    if ($path) { $path.Dispose() }
    if ($frame) { $frame.Dispose() }
    if ($white) { $white.Dispose() }
    if ($black) { $black.Dispose() }
    $graphics.Dispose()
}

try {
    $bitmap.Save($output, [Drawing.Imaging.ImageFormat]::Png)
}
finally {
    $bitmap.Dispose()
}

# A Windows ICO can embed a PNG directly. This makes the shortcut icon an
# exact derivative of the transparent application PNG, not a second design.
$iconOutput = Join-Path $parent "talven.ico"
$pngBytes = [IO.File]::ReadAllBytes($output)
$stream = [IO.MemoryStream]::new()
$writer = [IO.BinaryWriter]::new($stream)
try {
    $writer.Write([UInt16]0)       # reserved
    $writer.Write([UInt16]1)       # icon type
    $writer.Write([UInt16]1)       # image count
    $writer.Write([Byte]0)         # 256px width
    $writer.Write([Byte]0)         # 256px height
    $writer.Write([Byte]0)         # palette colors
    $writer.Write([Byte]0)         # reserved
    $writer.Write([UInt16]1)       # planes
    $writer.Write([UInt16]32)      # bit depth
    $writer.Write([UInt32]$pngBytes.Length)
    $writer.Write([UInt32]22)      # header + one directory entry
    $writer.Write($pngBytes)
    [IO.File]::WriteAllBytes($iconOutput, $stream.ToArray())
}
finally {
    $writer.Dispose()
    $stream.Dispose()
}

Write-Output "Generated Talven logo: $output"
Write-Output "Generated Talven shortcut icon: $iconOutput"
