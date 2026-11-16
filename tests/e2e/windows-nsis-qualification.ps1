param(
  [Parameter(Mandatory=$true)][string]$QualificationRoot,
  [Parameter(Mandatory=$true)][ValidateSet('install','upgrade')][string]$Phase,
  [Parameter(Mandatory=$true)][string]$InstallerSha256,
  [string]$PreviousInstallerSha256
)
# Exact, new QA roots only. No existing installation, profile or process is adopted.
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$guid='464d4064-ec1c-537a-a6b7-75c6ffc1fdad'
$base=Join-Path $env:LOCALAPPDATA 'DataHarnessQualification'
$root=[IO.Path]::GetFullPath($QualificationRoot)
$stage=Join-Path $root $(if($Phase -eq 'install'){'installed'}else{'upgrade'})
$install=Join-Path $stage 'app'
$exe=Join-Path $install 'data-harness.exe'
$installer=Join-Path $root 'installer-0.5.0.exe'
$oldInstaller=Join-Path $root 'installer-0.4.0.exe'
$cache=Join-Path $env:LOCALAPPDATA '@data-harnessconsole-updater'
$normalProfile=Join-Path $env:APPDATA 'data-harness-desktop'
# Protect both current and pre-rebrand shortcuts belonging to real installations.
$shortcuts=@(foreach($name in @('Data Explorer.lnk','Data Harness.lnk')){
  (Join-Path ([Environment]::GetFolderPath('Desktop')) $name)
  (Join-Path $env:APPDATA ('Microsoft\Windows\Start Menu\Programs\'+$name))
  (Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) $name)
  (Join-Path ([Environment]::GetFolderPath('CommonStartMenu')) ('Programs\'+$name))})
$keys=@(foreach($hive in @('HKEY_CURRENT_USER','HKEY_LOCAL_MACHINE')){
  foreach($subkey in @(('Software\'+$guid),('Software\WOW6432Node\'+$guid),
    ('Software\Microsoft\Windows\CurrentVersion\Uninstall\'+$guid),
    ('Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\'+$guid))){
    'Registry::'+$hive+'\'+$subkey}})
$registered='Registry::HKEY_CURRENT_USER\Software\'+$guid
$uninstallKey='Registry::HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Uninstall\'+$guid
$receipt=[ordered]@{schema_version=1;platform='win32';version='0.5.0';phase=$Phase;
  scope='isolated_actual_nsis_per_user_install_upgrade_uninstall';status='not_run';
  interversion_upgrade_tested=$false;app_id='com.dataharness.console';app_guid=$guid;
  real_identity_provider=$false;real_provider_account=$false;source_connections=$false;
  publisher_signed=$false;powershell_execution_policy_override=$false;
  qualification_root=$root;installation_directory=$install;checks=@();created_processes=@();
  limits=@('External managed-profile and preference files are checked by hash; reopening an old Chromium userData profile is not claimed. Fresh qualification profiles remain mandatory.');
  installer_sha256=$InstallerSha256;nsis_started=$false}
$receiptName=if($Phase -eq 'install'){'nsis-qualification.json'}else{'upgrade-qualification.json'}
function Assert([bool]$condition,[string]$message){if(!$condition){throw $message}}
function Hash([string]$file){(Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()}
function Check([string]$name){$receipt.checks+=@{name=$name;status='passed'};Write-Output ('PASS '+$name)}
function AssertNoProcesses {
  # The stock NSIS template can close all applications by basename. Never let
  # that branch touch an unrelated window: require zero product processes.
  $running=@(Get-CimInstance Win32_Process -Filter "Name = 'data-harness.exe'")
  Assert ($running.Count -eq 0) 'NSIS withheld: a Data Explorer process is running; no process was stopped.'
}
function RunOwned([string]$file,[string]$arguments,[int]$timeout=120000){
  Assert ($file.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase)) 'Executable outside marked qualification root'
  Assert (Test-Path -LiteralPath $file -PathType Leaf) 'Qualification executable missing'
  $start=New-Object System.Diagnostics.ProcessStartInfo
  $start.FileName=$file;$start.Arguments=$arguments;$start.WorkingDirectory=$root
  $start.UseShellExecute=$false;$start.CreateNoWindow=$false
  $start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true
  $start.EnvironmentVariables.Clear()
  foreach($key in @('SystemRoot','SystemDrive','WINDIR','COMSPEC','APPDATA','LOCALAPPDATA','USERPROFILE','USERNAME')){
    $value=[Environment]::GetEnvironmentVariable($key);if($value){$start.EnvironmentVariables[$key]=$value}}
  $start.EnvironmentVariables['TEMP']=Join-Path $root 'tmp'
  $start.EnvironmentVariables['TMP']=Join-Path $root 'tmp'
  $start.EnvironmentVariables['PATH']=Join-Path $env:SystemRoot 'System32'
  $process=New-Object System.Diagnostics.Process;$process.StartInfo=$start
  Assert ($process.Start()) 'Qualification process did not start'
  $receipt.created_processes+=@{pid=$process.Id;file=$file;arguments=$arguments}
  $stdout=$process.StandardOutput.ReadToEndAsync();$stderr=$process.StandardError.ReadToEndAsync()
  if(!$process.WaitForExit($timeout)){
    # The retained handle and exact executable must still name our live parent.
    # Stop its descendants too (the renderer process is a child of node.exe).
    Assert (!$process.HasExited) 'Owned timeout process exited before cleanup'
    $observed=Get-CimInstance Win32_Process -Filter ('ProcessId = '+$process.Id)
    Assert ($observed.ExecutablePath -eq $file) 'Owned timeout PID identity changed; no process stopped'
    $stop=Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\taskkill.exe') -ArgumentList @('/PID',[string]$process.Id,'/T','/F') -Wait -PassThru -WindowStyle Hidden
    $receipt.timeout_tree_cleanup=@{pid=$process.Id;verified_executable=$observed.ExecutablePath;exit_code=$stop.ExitCode}
    throw ('Owned qualification process timed out: '+$file)}
  [Console]::Out.Write($stdout.Result);[Console]::Error.Write($stderr.Result)
  $process.Refresh();Assert ($process.ExitCode -eq 0) ('Qualification process exit '+$process.ExitCode)
}
function RunInstaller([string]$file){
  AssertNoProcesses
  $receipt.nsis_started=$true
  RunOwned $file ('/S /currentuser /no-desktop-shortcut /D='+$install)
}
function AssertInstalled([string]$version){
  Assert (Test-Path -LiteralPath $exe -PathType Leaf) 'Installed executable absent'
  Assert ((Get-Item -LiteralPath $exe).VersionInfo.ProductVersion -in @($version,($version+'.0'))) 'Installed file version mismatch'
  Assert ((Get-ItemProperty -LiteralPath $registered).InstallLocation -eq $install) 'Installation registry target mismatch'
  Assert ((Get-ItemProperty -LiteralPath $uninstallKey).DisplayVersion -eq $version) 'Registered version mismatch'
  foreach($shortcut in $shortcuts){if(Test-Path -LiteralPath $shortcut){
    $target=(New-Object -ComObject WScript.Shell).CreateShortcut($shortcut).TargetPath
    Assert ($target -eq $exe) 'Unexpected shortcut target'}}
  Assert (!(Test-Path -LiteralPath $normalProfile)) 'Standard user profile changed'
}
function UninstallOwned {
  AssertNoProcesses
  Assert ((Get-ItemProperty -LiteralPath $registered).InstallLocation -eq $install) 'Uninstall target not owned'
  RunOwned (Join-Path $install 'Uninstall data-harness.exe') '/S /currentuser'
  $deadline=[DateTime]::UtcNow.AddSeconds(30)
  do {
    $pending=Test-Path -LiteralPath $install
    foreach($key in $keys){if(Test-Path -LiteralPath $key){$pending=$true}}
    foreach($shortcut in $shortcuts){if(Test-Path -LiteralPath $shortcut){$pending=$true}}
    if($pending){Start-Sleep -Milliseconds 100}
  }while($pending -and [DateTime]::UtcNow -lt $deadline)
  Assert (!$pending) 'Owned uninstall did not finish; files preserved for inspection'
}
try {
  Assert ((Split-Path -Parent $root) -eq $base) 'Qualification root outside allowed parent'
  Assert ((Split-Path -Leaf $root) -match '^t3-0\.5\.0-[a-f0-9]{32}$') 'Qualification root name invalid'
  Assert ((Get-Content -Raw -LiteralPath (Join-Path $root '.harness-t3-qualification')) -ceq "data-harness-t3-qualification-v1`n") 'Qualification marker invalid'
  Assert ((Hash $installer) -ceq $InstallerSha256) 'New installer checksum mismatch'
  if($Phase -eq 'upgrade'){
    Assert ($PreviousInstallerSha256 -match '^[a-f0-9]{64}$') 'Previous installer checksum required'
    Assert ((Hash $oldInstaller) -ceq $PreviousInstallerSha256) 'Previous installer checksum mismatch'}
  foreach($key in $keys){Assert (!(Test-Path -LiteralPath $key)) ('Registry collision: '+$key)}
  foreach($target in ($shortcuts+@($cache,$normalProfile,$install))){Assert (!(Test-Path -LiteralPath $target)) ('Existing user path collision: '+$target)}
  AssertNoProcesses
  Check 'preflight_no_user_install_registry_shortcut_profile_cache_or_process_collision'
  $managed=Join-Path $stage 'external-managed-profile.json'
  $preferences=Join-Path $stage 'external-preferences-canary.json'
  Assert (!(Test-Path -LiteralPath $managed)) 'Managed canary already exists'
  Assert (!(Test-Path -LiteralPath $preferences)) 'Preference canary already exists'
  [IO.File]::WriteAllText($managed,'{"server_url":"https://qualification.example.invalid","external_link_origins":[]}')
  [IO.File]::WriteAllText($preferences,'{"qualification_canary":"preferences-kept-across-installers","theme":"dark"}')
  $managedHash=Hash $managed;$preferencesHash=Hash $preferences
  if($Phase -eq 'upgrade'){
    RunInstaller $oldInstaller;AssertInstalled '0.4.0'
    $receipt.previous_version='0.4.0';$receipt.previous_payload_sha256=Hash (Join-Path $install 'resources\app.asar')
    Check 'actual_previous_0_4_0_install_in_isolated_target'
  }
  RunInstaller $installer;AssertInstalled '0.5.0'
  $receipt.installed_payload_sha256=Hash (Join-Path $install 'resources\app.asar')
  if($Phase -eq 'upgrade'){
    Assert ($receipt.previous_payload_sha256 -ne $receipt.installed_payload_sha256) 'Upgrade payload unchanged'
    $receipt.interversion_upgrade_tested=$true
    Check 'actual_0_4_0_to_0_5_0_upgrade_same_install_location'
  }else{Check 'actual_0_5_0_nsis_install_and_registered_version'}
  Assert ((Hash $managed) -ceq $managedHash) 'Installer changed external managed profile'
  Assert ((Hash $preferences) -ceq $preferencesHash) 'Installer changed external preference canary'
  $receipt.canaries=@{managed_profile_sha256=$managedHash;preference_sha256=$preferencesHash;
    external_files_preserved=$true;old_chromium_profile_reopened=$false}
  Check 'external_managed_profile_and_preference_canary_preserved'
  RunOwned (Join-Path $root 'tools\node.exe') ('"'+(Join-Path $root 'windows-desktop.cjs')+'" "'+$stage+'"') 180000
  $windowReceipt=Get-Content -Raw -LiteralPath (Join-Path $stage 'windows-qualification.json') | ConvertFrom-Json
  Assert ($windowReceipt.status -eq 'passed') 'Installed renderer qualification failed'
  Assert ($windowReceipt.checks.Count -eq 9) 'Installed renderer has incomplete nine-case recipe'
  $receipt.installed_renderer_checks=$windowReceipt.checks.Count
  Check 'installed_program_runs_all_nine_windows_renderer_and_backend_fixture_cases'
  UninstallOwned
  Assert ((Hash $managed) -ceq $managedHash) 'Uninstall changed external managed profile'
  Assert ((Hash $preferences) -ceq $preferencesHash) 'Uninstall changed preference canary'
  Assert (!(Test-Path -LiteralPath $normalProfile)) 'Standard user profile changed'
  Check 'owned_uninstall_preserves_external_files_and_does_not_touch_user_profile'
  if(Test-Path -LiteralPath $cache){
    $files=@(Get-ChildItem -LiteralPath $cache -File -Recurse)
    $receipt.generated_cache=@($files|ForEach-Object{@{path=$_.FullName;sha256=(Hash $_.FullName)}})
    foreach($file in $files){Assert ($file.Name -eq 'installer.exe') 'Unexpected cache file'
      Assert ((Hash $file.FullName) -in @($InstallerSha256,$PreviousInstallerSha256)) 'Cache content is not a created installer'}
    Remove-Item -LiteralPath $cache -Recurse -Force
  }
  AssertNoProcesses
  Check 'created_cache_only_cleanup_and_no_product_process_remaining'
  $receipt.status='passed'
}catch {
  $receipt.status=if($receipt.nsis_started){'failed'}else{'not_run'}
  $receipt.failure=$_.Exception.Message
  [Console]::Error.WriteLine($receipt.failure)
  if($receipt.nsis_started -and (Test-Path -LiteralPath $registered)){
    try{
      if((Get-ItemProperty -LiteralPath $registered).InstallLocation -eq $install){
        UninstallOwned
        $receipt.failure_cleanup='owned_installation_removed'
      }
    }catch{$receipt.failure_cleanup='withheld_or_failed';$receipt.failure_cleanup_reason=$_.Exception.Message}
  }
}finally {
  $receipt|ConvertTo-Json -Depth 12|Set-Content -LiteralPath (Join-Path $root $receiptName) -Encoding UTF8
}
if($receipt.status -ne 'passed'){exit 1}
