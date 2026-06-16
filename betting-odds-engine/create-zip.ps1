$path = 'F:\Double X\X\Arbs\betting-odds-engine'
$files = @(
    "$path\workers\__init__.py",
    "$path\core\__init__.py",
    "$path\scrapers\__init__.py",
    "$path\db\__init__.py",
    "$path\api\__init__.py",
    "$path\docker-compose.yml"
)
Compress-Archive -Path $files -DestinationPath "$path\betting-odds-engine-fixes.zip" -Force
Write-Host "Zip created successfully"
