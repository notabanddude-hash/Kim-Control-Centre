using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace KimChatHost
{
    internal static class Program
    {
        private static Uri _startUri;
        private static Uri _origin;
        private static string _profileDirectory;
        private static BrowserPanel _panel;
        private static WebView2 _webView;
        private static ApplicationContext _applicationContext;

        [STAThread]
        private static void Main(string[] args)
        {
            try
            {
                IntPtr parent = ReadParent(args);
                _startUri = ReadLocalUrl(args);
                _origin = new Uri(_startUri.GetLeftPart(UriPartial.Authority));
                _profileDirectory = ReadProfileDirectory(args);

                NativeMethods.MatchThreadDpiAwareness(parent);
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);

                _applicationContext = new ApplicationContext();
                _panel = new BrowserPanel(parent);
                _panel.SetBounds(0, 0, 1, 1);
                _panel.Visible = false;
                _panel.CreateControl();
                NativeMethods.ShowWindow(_panel.Handle, NativeMethods.SW_HIDE);

                _webView = new WebView2();
                _webView.Dock = DockStyle.Fill;
                _panel.Controls.Add(_webView);
                _panel.BringToFront();

                StartCommandReader();
                Emit("attached", "hwnd", _panel.Handle.ToInt64().ToString(CultureInfo.InvariantCulture));
                Application.Idle += OnApplicationIdle;
                Application.Run(_applicationContext);
            }
            catch (Exception error)
            {
                Emit("error", "message", error.Message);
                Environment.ExitCode = 1;
            }
            finally
            {
                if (_panel != null)
                {
                    _panel.Dispose();
                }
            }
        }

        private static void OnApplicationIdle(object sender, EventArgs args)
        {
            Application.Idle -= OnApplicationIdle;
            InitializeBrowserAsync();
        }

        private static async void InitializeBrowserAsync()
        {
            try
            {
                Directory.CreateDirectory(_profileDirectory);
                CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(
                    null, _profileDirectory, null
                );
                await _webView.EnsureCoreWebView2Async(environment);

                CoreWebView2 core = _webView.CoreWebView2;
                core.NavigationStarting += OnNavigationStarting;
                core.NewWindowRequested += OnNewWindowRequested;
                core.NavigationCompleted += OnNavigationCompleted;
                core.Navigate(_startUri.AbsoluteUri);
            }
            catch (Exception error)
            {
                Emit("error", "message", error.Message);
                if (_applicationContext != null)
                {
                    _applicationContext.ExitThread();
                }
            }
        }

        private static void OnNavigationStarting(
            object sender,
            CoreWebView2NavigationStartingEventArgs args
        )
        {
            if (IsAllowedOrigin(args.Uri))
            {
                return;
            }

            args.Cancel = true;
            OpenExternalHttpUrl(args.Uri);
        }

        private static void OnNewWindowRequested(
            object sender,
            CoreWebView2NewWindowRequestedEventArgs args
        )
        {
            args.Handled = true;
            if (IsAllowedOrigin(args.Uri))
            {
                _webView.CoreWebView2.Navigate(args.Uri);
            }
            else
            {
                OpenExternalHttpUrl(args.Uri);
            }
        }

        private static void OnNavigationCompleted(
            object sender,
            CoreWebView2NavigationCompletedEventArgs args
        )
        {
            if (args.IsSuccess)
            {
                Emit("ready");
            }
            else
            {
                Emit("navigation_error", "message", args.WebErrorStatus.ToString());
            }
        }

        private static bool IsAllowedOrigin(string value)
        {
            Uri candidate;
            return Uri.TryCreate(value, UriKind.Absolute, out candidate)
                && String.Equals(candidate.Scheme, _origin.Scheme, StringComparison.OrdinalIgnoreCase)
                && String.Equals(candidate.Host, _origin.Host, StringComparison.OrdinalIgnoreCase)
                && candidate.Port == _origin.Port
                && String.IsNullOrEmpty(candidate.UserInfo);
        }

        private static void OpenExternalHttpUrl(string value)
        {
            Uri candidate;
            if (!Uri.TryCreate(value, UriKind.Absolute, out candidate)
                || (candidate.Scheme != Uri.UriSchemeHttp && candidate.Scheme != Uri.UriSchemeHttps))
            {
                return;
            }

            try
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = candidate.AbsoluteUri,
                    UseShellExecute = true
                });
            }
            catch (Exception error)
            {
                Emit("error", "message", "Could not open the external link: " + error.Message);
            }
        }

        private static void StartCommandReader()
        {
            Thread reader = new Thread(delegate()
            {
                string line;
                while ((line = Console.ReadLine()) != null)
                {
                    string[] parts = line.Split('|');
                    string command = parts[0];
                    if (command == "close")
                    {
                        RunOnUiThread(delegate()
                        {
                            if (_webView != null)
                            {
                                _webView.Dispose();
                            }
                            _applicationContext.ExitThread();
                        });
                    }
                    else if (command == "hide")
                    {
                        RunOnUiThread(delegate()
                        {
                            _panel.Hide();
                            NativeMethods.ShowWindow(_panel.Handle, NativeMethods.SW_HIDE);
                        });
                    }
                    else if (command == "show")
                    {
                        RunOnUiThread(delegate()
                        {
                            _panel.Show();
                            NativeMethods.ShowWindow(_panel.Handle, NativeMethods.SW_SHOW);
                        });
                    }
                    else if (command == "reload")
                    {
                        RunOnUiThread(delegate()
                        {
                            if (_webView != null && _webView.CoreWebView2 != null)
                            {
                                _webView.CoreWebView2.Reload();
                            }
                        });
                    }
                    else if (command == "resize" && parts.Length == 5)
                    {
                        int x, y, width, height;
                        if (Int32.TryParse(parts[1], out x)
                            && Int32.TryParse(parts[2], out y)
                            && Int32.TryParse(parts[3], out width)
                            && Int32.TryParse(parts[4], out height))
                        {
                            RunOnUiThread(delegate()
                            {
                                _panel.SetBounds(x, y, Math.Max(1, width), Math.Max(1, height));
                            });
                        }
                    }
                }
            });
            reader.IsBackground = true;
            reader.Name = "KimChatHost-Commands";
            reader.Start();
        }

        private static void RunOnUiThread(MethodInvoker action)
        {
            if (_panel == null || _panel.IsDisposed || !_panel.IsHandleCreated)
            {
                return;
            }

            try
            {
                _panel.BeginInvoke(action);
            }
            catch (InvalidOperationException)
            {
                // The host is already closing.
            }
        }

        private static IntPtr ReadParent(string[] args)
        {
            string value = ReadArgument(args, "parent");
            long handle;
            if (!Int64.TryParse(value, NumberStyles.Integer, CultureInfo.InvariantCulture, out handle)
                || handle == 0)
            {
                throw new ArgumentException("A valid Tk host window handle is required.");
            }

            IntPtr parent = new IntPtr(handle);
            if (!NativeMethods.IsWindow(parent))
            {
                throw new ArgumentException("The Tk host window is no longer available.");
            }
            return parent;
        }

        private static Uri ReadLocalUrl(string[] args)
        {
            Uri url;
            if (!Uri.TryCreate(ReadArgument(args, "url"), UriKind.Absolute, out url)
                || url.Scheme != Uri.UriSchemeHttp
                || !url.IsLoopback
                || !String.IsNullOrEmpty(url.UserInfo))
            {
                throw new ArgumentException("The embedded chat URL must be a local HTTP origin.");
            }
            return url;
        }

        private static string ReadProfileDirectory(string[] args)
        {
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string expectedRoot = Path.GetFullPath(Path.Combine(localAppData, "KimControlCentre", "WebView2"));
            string supplied = Path.GetFullPath(ReadArgument(args, "profile"));
            if (!String.Equals(
                supplied.TrimEnd(Path.DirectorySeparatorChar),
                expectedRoot.TrimEnd(Path.DirectorySeparatorChar),
                StringComparison.OrdinalIgnoreCase
            ))
            {
                throw new ArgumentException("The browser profile must use the dedicated per-user app-data directory.");
            }
            return supplied;
        }

        private static string ReadArgument(string[] args, string name)
        {
            string prefix = "--" + name + "=";
            foreach (string argument in args)
            {
                if (argument.StartsWith(prefix, StringComparison.Ordinal))
                {
                    return argument.Substring(prefix.Length);
                }
            }
            throw new ArgumentException("Missing required host argument: " + name);
        }

        private static void Emit(string type)
        {
            Console.WriteLine("{\"type\":\"" + Escape(type) + "\"}");
            Console.Out.Flush();
        }

        private static void Emit(string type, string key, string value)
        {
            Console.WriteLine(
                "{\"type\":\"" + Escape(type) + "\",\"" + Escape(key) + "\":\"" + Escape(value) + "\"}"
            );
            Console.Out.Flush();
        }

        private static string Escape(string value)
        {
            return (value ?? String.Empty)
                .Replace("\\", "\\\\")
                .Replace("\"", "\\\"")
                .Replace("\r", " ")
                .Replace("\n", " ");
        }
    }

    internal sealed class BrowserPanel : Panel
    {
        private const int WS_CHILD = 0x40000000;
        private const int WS_CLIPSIBLINGS = 0x04000000;
        private const int WS_POPUP = unchecked((int)0x80000000);
        private readonly IntPtr _parent;

        internal BrowserPanel(IntPtr parent)
        {
            _parent = parent;
            TabStop = false;
        }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams parameters = base.CreateParams;
                parameters.Parent = _parent;
                parameters.Style = (parameters.Style | WS_CHILD | WS_CLIPSIBLINGS) & ~WS_POPUP;
                return parameters;
            }
        }
    }

    internal static class NativeMethods
    {
        internal const int SW_HIDE = 0;
        internal const int SW_SHOW = 5;

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool IsWindow(IntPtr handle);

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool ShowWindow(IntPtr handle, int command);

        [DllImport("user32.dll", SetLastError = true)]
        internal static extern IntPtr GetWindowDpiAwarenessContext(IntPtr handle);

        [DllImport("user32.dll", SetLastError = true)]
        internal static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

        internal static void MatchThreadDpiAwareness(IntPtr parent)
        {
            IntPtr parentContext = GetWindowDpiAwarenessContext(parent);
            if (parentContext == IntPtr.Zero || SetThreadDpiAwarenessContext(parentContext) == IntPtr.Zero)
            {
                throw new System.ComponentModel.Win32Exception(
                    Marshal.GetLastWin32Error(),
                    "Could not match the chat host's DPI awareness to the Tk window."
                );
            }
        }
    }
}
