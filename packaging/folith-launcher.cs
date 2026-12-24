// Folith console launcher (bin\folith.exe) — #1096 / #1097 rework.
//
// A tiny console-subsystem forwarder.  The real console runtime lives at
// ..\_internal\folith.exe in the same one-folder bundle; keeping the runtime
// inside _internal lets it reuse the existing PyInstaller libraries without a
// second copy.  This launcher inherits the caller's stdio, forwards arguments
// and returns the child's exit code unchanged.  When the parent has no
// console (for example a pipe caller using CREATE_NO_WINDOW) the child is
// also started with CREATE_NO_WINDOW, so no console window flashes.
//
// Ctrl+C: we register a real handler delegate (never the NULL-handler ignore
// form, whose ignore state is inherited by the child and would make Ctrl+C
// ineffective in the console runtime).  The handler returns true only
// for CTRL_C_EVENT and CTRL_BREAK_EVENT, keeping the launcher alive while the
// child handles the signal and returns its own exit code (e.g. 4).  A static
// field keeps the delegate alive for the process lifetime.
//
// Job Object: the child is created suspended, assigned to a Job Object with
// KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK and then resumed.  If the launcher
// is killed (AI agent timeout, Task Manager, closing the terminal), Windows
// closes the last job handle and terminates the console runtime; background
// translation workers it started are allowed to break away and keep running.
// If the environment refuses a Job Object the child still runs normally.
using System;
using System.ComponentModel;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;

internal static class Program
{
    private const uint CREATE_SUSPENDED = 0x00000004;
    private const uint CREATE_NO_WINDOW = 0x08000000;
    private const uint INFINITE = 0xFFFFFFFF;
    private const uint WAIT_FAILED = 0xFFFFFFFF;
    private const int STARTF_USESTDHANDLES = 0x00000100;
    private const uint HANDLE_FLAG_INHERIT = 0x00000001;
    private const int STD_INPUT_HANDLE = -10;
    private const int STD_OUTPUT_HANDLE = -11;
    private const int STD_ERROR_HANDLE = -12;
    private const uint JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800;
    private const uint JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000;
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
    private const int JobObjectExtendedLimitInformation = 9;
    private const uint CTRL_C_EVENT = 0;
    private const uint CTRL_BREAK_EVENT = 1;

    private delegate bool ConsoleCtrlDelegate(uint ctrlType);
    private static readonly ConsoleCtrlDelegate ConsoleHandler = OnConsoleCtrl;

    private static bool OnConsoleCtrl(uint ctrlType)
    {
        // Consume only Ctrl+C and Ctrl+Break in the launcher; the console
        // runtime receives the same event independently and decides its exit.
        return ctrlType == CTRL_C_EVENT || ctrlType == CTRL_BREAK_EVENT;
    }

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

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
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
    private static extern bool SetConsoleCtrlHandler(ConsoleCtrlDelegate handler, bool add);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetStdHandle(int nStdHandle);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetHandleInformation(IntPtr hObject, uint dwMask, uint dwFlags);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObjectW(IntPtr lpJobAttributes, string lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(IntPtr hJob, int infoClass,
        ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION info, uint length);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint ResumeThread(IntPtr hThread);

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
        // Real handler delegate: unlike the NULL-handler ignore form its
        // ignore state is not inherited by the console runtime.
        try { SetConsoleCtrlHandler(ConsoleHandler, true); } catch { }
        var si = new STARTUPINFO();
        si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
        // Always pass the caller's standard handles explicitly.  This is what
        // makes pipes work when the caller used CREATE_NO_WINDOW and the
        // launcher therefore has no console whose handles could be inherited.
        IntPtr hIn = GetStdHandle(STD_INPUT_HANDLE);
        IntPtr hOut = GetStdHandle(STD_OUTPUT_HANDLE);
        IntPtr hErr = GetStdHandle(STD_ERROR_HANDLE);
        if (hIn != IntPtr.Zero && hIn != new IntPtr(-1)) SetHandleInformation(hIn, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
        if (hOut != IntPtr.Zero && hOut != new IntPtr(-1)) SetHandleInformation(hOut, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
        if (hErr != IntPtr.Zero && hErr != new IntPtr(-1)) SetHandleInformation(hErr, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdInput = hIn;
        si.hStdOutput = hOut;
        si.hStdError = hErr;
        PROCESS_INFORMATION pi;
        var cmd = new StringBuilder(QuoteArgument(target) + " " + JoinArguments(args));
        uint flags = CREATE_SUSPENDED | (GetConsoleWindow() == IntPtr.Zero ? CREATE_NO_WINDOW : 0u);
        bool started = CreateProcessW(target, cmd, IntPtr.Zero, IntPtr.Zero, true, flags,
            IntPtr.Zero, null, ref si, out pi);
        if (!started)
        {
            int code = Marshal.GetLastWin32Error();
            Console.Error.WriteLine("folith: could not start console runtime: " + new Win32Exception(code).Message);
            Console.Error.Flush();
            return 1;
        }
        IntPtr job = IntPtr.Zero;
        try
        {
            // Best effort: if this environment refuses job objects (or the
            // launcher is already in a non-breakaway job), run normally.
            try
            {
                job = CreateJobObjectW(IntPtr.Zero, null);
                if (job != IntPtr.Zero)
                {
                    var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK;
                    uint length = (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
                    if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, ref info, length) ||
                        !AssignProcessToJobObject(job, pi.hProcess))
                    {
                        CloseHandle(job);
                        job = IntPtr.Zero;
                    }
                }
            }
            catch
            {
                if (job != IntPtr.Zero) { try { CloseHandle(job); } catch { } job = IntPtr.Zero; }
            }
            if (ResumeThread(pi.hThread) == 0xFFFFFFFF)
            {
                Console.Error.WriteLine("folith: could not resume console runtime: " + new Win32Exception(Marshal.GetLastWin32Error()).Message);
                return 1;
            }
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
            // Closing the last job handle kills any runtime still assigned;
            // detached background workers already broke away and survive.
            if (job != IntPtr.Zero) CloseHandle(job);
        }
    }
}
