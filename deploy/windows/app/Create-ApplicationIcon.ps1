# Windows resource for the two links used by the panel's Brand component.
param([Parameter(Mandatory=$true)][string]$Destination)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$sizes = @(16,20,24,32,40,48,64,96,128,256)
$images = [Collections.Generic.List[byte[]]]::new()
foreach ($size in $sizes) {
    $canvas = [Drawing.Bitmap]::new(512,512)
    $g = [Drawing.Graphics]::FromImage($canvas)
    $plate = [Drawing.Drawing2D.GraphicsPath]::new()
    $stroke = [Drawing.Pen]::new([Drawing.Color]::White, $(if ($size -le 24) { 43 } else { 38 }))
    $color = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#1b2532'))
    try {
        $g.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $plate.AddArc(6,6,212,212,180,90)
        $plate.AddArc(294,6,212,212,270,90)
        $plate.AddArc(294,294,212,212,0,90)
        $plate.AddArc(6,294,212,212,90,90)
        $plate.CloseFigure()
        $g.FillPath($color,$plate)
        $g.TranslateTransform(256,256)
        $g.RotateTransform(-31)
        $stroke.StartCap = $stroke.EndCap = [Drawing.Drawing2D.LineCap]::Round
        foreach ($turn in 0,1) {
            $link = [Drawing.Drawing2D.GraphicsPath]::new()
            try {
                $link.AddLine(-10,0,-94,0)
                $link.AddArc(-154,-120,120,120,90,180)
                $link.AddLine(-94,-120,22,-120)
                $link.AddArc(-38,-120,120,120,270,87)
                $g.DrawPath($stroke,$link)
            } finally { $link.Dispose() }
            $g.RotateTransform(180)
            $stroke.Color = [Drawing.ColorTranslator]::FromHtml('#ff784f')
        }
        $small = [Drawing.Bitmap]::new($size,$size)
        $draw = [Drawing.Graphics]::FromImage($small)
        $data = [IO.MemoryStream]::new()
        try {
            $draw.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $draw.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::HighQuality
            $draw.DrawImage($canvas,0,0,$size,$size)
            $small.Save($data, [Drawing.Imaging.ImageFormat]::Png)
            $images.Add($data.ToArray())
        } finally { $draw.Dispose(); $small.Dispose(); $data.Dispose() }
    } finally { $plate.Dispose(); $stroke.Dispose(); $color.Dispose(); $g.Dispose(); $canvas.Dispose() }
}
$writer = [IO.BinaryWriter]::new([IO.File]::Open($Destination,[IO.FileMode]::CreateNew))
try {
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    for ($i=0; $i -lt $sizes.Count; $i++) {
        $edge = [byte]($sizes[$i] % 256)
        $writer.Write([byte[]]@($edge,$edge,0,0))
        $writer.Write([uint16]1)
        $writer.Write([uint16]32)
        $writer.Write([uint32]$images[$i].Length)
        $writer.Write([uint32]$offset)
        $offset += $images[$i].Length
    }
    foreach ($item in $images) { $writer.Write($item) }
} finally { $writer.Dispose() }
