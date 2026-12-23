// Folith console launcher (bin\folith.exe) — #1096.
//
// A tiny console-subsystem forwarder.  The real console runtime lives at
// ..\_internal\folith.exe in the same one-folder bundle; keeping the runtime
// inside _internal lets it reuse the existing PyInstaller libraries without a
// second copy.  This launcher inherits the caller's stdio, forwards arguments
// and returns the child's exit code unchanged.  When the parent has no
// console (for example a pipe caller using CREATE_NO_WINDOW) the child is
// also started with CREATE_NO_WINDOW, so no console window flashes.
using System;
using System.ComponentModel;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

internal static class Program
{
    private const uint CREATE_NO_WINDOW = 0x08000000;
    private const uint INFINITE = 0xFFFFFFFF;
    private const uint WAIT_FAILED = 0xFFFFFFFF;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO
    {
        public int cb;
        public IntPtr lpReserved;
        public IntPtr lpDesktop;
        public IntPtr lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION
    {
        public IntPtr hProcess, hThread;
        public int dwProcessId, dwThreadId;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcessW(string lpApplicationName, StringBuilder lpCommandLine,
        IntPtr lpProcessAttributes, IntPtr lpThreadAttributes, bool bInheritHandles, uint dwCreationFlags,
        IntPtr lpEnvironment, string lpCurrentDirectory, ref STARTUPINFO lpStartupInfo,
        out PROCESS_INFORMATION lpProcessInformation);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetExitCodeProcess(IntPtr hProcess, out uint lpExitCode);

    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll")]
    private static extern IntPtr GetConsoleWindow();

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetConsoleCtrlHandler(IntPtr handler, bool add);

    private static string QuoteArgument(string arg)
    {
        if (arg == null) arg = "";
        if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"', '\n', '\r' }) < 0) return arg;
        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\')
            {
                backslashes++;
            }
            else if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                if (backslashes > 0) { sb.Append('\\', backslashes); backslashes = 0; }
                sb.Append(c);
            }
        }
        if (backslashes > 0) sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    private static string JoinArguments(string[] args)
    {
        var sb = new StringBuilder();
        for (int i = 0; i < args.Length; i++)
        {
            if (i > 0) sb.Append(' ');
            sb.Append(QuoteArgument(args[i]));
        }
        return sb.ToString();
    }

    private static int Main(string[] args)
    {
        string exeDir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        string target = Path.GetFullPath(Path.Combine(exeDir, "..", "_internal", "folith.exe"));
        if (!File.Exists(target))
        {
            Console.Error.WriteLine("folith: console runtime not found: " + target);
            Console.Error.Flush();
            return 1;
        }
        // The launcher only waits for the child; Ctrl+C is handled by the
        // console runtime so it can save progress and return its own code.
        try { SetConsoleCtrlHandler(IntPtr.Zero, true); } catch { }
        var si = new STARTUPINFO();
        si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
        PROCESS_INFORMATION pi;
        var cmd = new StringBuilder(QuoteArgument(target) + " " + JoinArguments(args));
        uint flags = GetConsoleWindow() == IntPtr.Zero ? CREATE_NO_WINDOW : 0u;
        bool started = CreateProcessW(target, cmd, IntPtr.Zero, IntPtr.Zero, true, flags,
            IntPtr.Zero, null, ref si, out pi);
        if (!started)
        {
            int code = Marshal.GetLastWin32Error();
            Console.Error.WriteLine("folith: could not start console runtime: " + new Win32Exception(code).Message);
            Console.Error.Flush();
            return 1;
        }
        try
        {
            uint waited = WaitForSingleObject(pi.hProcess, INFINITE);
            if (waited == WAIT_FAILED)
            {
                Console.Error.WriteLine("folith: waiting for console runtime failed: " + new Win32Exception(Marshal.GetLastWin32Error()).Message);
                return 1;
            }
            uint exitCode;
            if (!GetExitCodeProcess(pi.hProcess, out exitCode))
            {
                Console.Error.WriteLine("folith: could not read console runtime exit code: " + new Win32Exception(Marshal.GetLastWin32Error()).Message);
                return 1;
            }
            return unchecked((int)exitCode);
        }
        finally
        {
            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
        }
    }
}
