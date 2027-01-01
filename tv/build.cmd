@echo off
setlocal
cd /d "%~dp0.."
set "TOOLS=%CD%\.tools\tv"
if not defined JAVA_HOME for /d %%D in ("%TOOLS%\jdk17*") do if exist "%%D\bin\javac.exe" set "JAVA_HOME=%%~fD"
if not defined ANDROID_HOME if defined ANDROID_SDK_ROOT set "ANDROID_HOME=%ANDROID_SDK_ROOT%"
if not defined ANDROID_HOME if exist "%LOCALAPPDATA%\Android\Sdk\platforms\android-35\android.jar" set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
if not defined ANDROID_HOME if not exist "tv\local.properties" (
    echo Set ANDROID_HOME to the Android SDK directory.
    exit /b 1
)
if not defined GRADLE_USER_HOME set "GRADLE_USER_HOME=%TOOLS%\gradle-home"
if not defined ANDROID_USER_HOME set "ANDROID_USER_HOME=%TOOLS%\android-user"
if not defined KYO_TV_PYTHON if exist ".venv\Scripts\python.exe" set "KYO_TV_PYTHON=%CD%\.venv\Scripts\python.exe"
call tv\gradlew.bat -p tv :app:publishTvDebug %*
if errorlevel 1 exit /b 1
echo APK: "%CD%\dist\Kara-YO-ke-TV-debug.apk"
echo Update: "%CD%\dist\Kara-YO-ke-TV-debug.json"
