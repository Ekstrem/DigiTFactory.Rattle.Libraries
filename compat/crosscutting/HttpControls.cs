using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Text;
using DigiTFactory.Libraries.CrossCutting.Resilience;
using Microsoft.Extensions.DependencyInjection;

// Two fixed HTTP/1.1 exchanges, not a general server or another xUnit Fact.
static class HttpControls
{
    static readonly byte[] Payload = [0x00, 0x7f, 0x80, 0xff];

    interface IProbe
    {
        Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token);
    }

    sealed class Probe(HttpClient http) : IProbe, IDisposable
    {
        public Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token) =>
            http.SendAsync(request, token);
        public void Dispose() => http.Dispose();
    }

    static void Check(bool condition, string message)
    {
        if (!condition) throw new InvalidDataException(message);
    }

    public static async Task Run()
    {
        using var limit = new CancellationTokenSource(TimeSpan.FromSeconds(15));
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var services = new ServiceCollection();
        services.AddResilientHttpClient<IProbe, Probe>(configureClient: client =>
        {
            client.BaseAddress = new Uri($"http://{listener.LocalEndpoint}/");
            client.DefaultRequestHeaders.Add("X-Client", "oracle");
            client.DefaultRequestHeaders.ExpectContinue = false;
        }, retryCount: 1).ConfigurePrimaryHttpMessageHandler(() => new SocketsHttpHandler
        {
            UseProxy = false, AllowAutoRedirect = false
        });
        await using var provider = services.BuildServiceProvider();
        var client = provider.GetRequiredService<IProbe>();
        var server = Serve(listener, limit.Token);
        var requests = Send(client, limit.Token);
        var first = await Task.WhenAny(server, requests);
        if (!first.IsCompletedSuccessfully) limit.Cancel();
        await Task.WhenAll(server, requests);
        Console.WriteLine("CrossCutting HTTP OK: typed DI; loopback GET 503 once; POST 201; exact headers and bodies");
    }

    static async Task Send(IProbe client, CancellationToken token)
    {
        using var get = new HttpRequestMessage(HttpMethod.Get, "health");
        get.Headers.Add("X-Request", "first");
        using var busy = await client.SendAsync(get, token);
        Check(busy.StatusCode == HttpStatusCode.ServiceUnavailable, "Expected GET 503");
        Check((await busy.Content.ReadAsByteArrayAsync(token)).SequenceEqual("busy"u8.ToArray()), "GET body");

        using var post = new HttpRequestMessage(HttpMethod.Post, "echo?case=2");
        post.Headers.Add("X-Request", "second");
        post.Headers.Authorization = new AuthenticationHeaderValue("Bearer", "synthetic.token.example");
        post.Content = new ByteArrayContent(Payload);
        post.Content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
        using var echo = await client.SendAsync(post, token);
        Check(echo.StatusCode == HttpStatusCode.Created, "Expected POST 201");
        Check(echo.Content.Headers.ContentType?.ToString() == "application/octet-stream", "POST response type");
        Check((await echo.Content.ReadAsByteArrayAsync(token)).SequenceEqual(Payload), "POST echo bytes");
    }

    static async Task Serve(TcpListener listener, CancellationToken token)
    {
        // A retry of the 503 would occupy the POST slot. No sleep or quiet-period assertion.
        foreach (var get in new[] { true, false })
        {
            using var peer = await listener.AcceptTcpClientAsync(token);
            using var stream = new BufferedStream(peer.GetStream());
            var lines = await ReadHead(stream, token);
            var expected = get ? "GET /health HTTP/1.1" : "POST /echo?case=2 HTTP/1.1";
            Check(lines[0] == expected, $"Expected {expected}, got {lines[0]}");
            var headers = lines.Skip(1).Select(line => line.Split(':', 2))
                .ToDictionary(pair => pair[0], pair => pair[1].Trim(), StringComparer.OrdinalIgnoreCase);
            Check(headers["Host"] == listener.LocalEndpoint.ToString(), "Configured authority");
            Check(headers["X-Client"] == "oracle" && headers["X-Request"] == (get ? "first" : "second"), "Test headers");
            Check(!headers.ContainsKey("Expect") && !headers.ContainsKey("Transfer-Encoding"), "Unexpected framing");
            byte[] body;
            if (get)
            {
                Check(!headers.ContainsKey("Authorization") && headers.GetValueOrDefault("Content-Length", "0") == "0", "GET headers");
                body = "busy"u8.ToArray();
            }
            else
            {
                Check(headers["Authorization"] == "Bearer synthetic.token.example", "POST authorization");
                Check(headers["Content-Type"] == "application/octet-stream" && headers["Content-Length"] == "4", "POST content headers");
                body = new byte[4];
                await stream.ReadExactlyAsync(body, token);
                Check(body.SequenceEqual(Payload), "POST request bytes");
            }
            var status = get ? "503 Service Unavailable" : "201 Created";
            var head = $"HTTP/1.1 {status}\r\nContent-Length: {body.Length}\r\nContent-Type: application/octet-stream\r\nConnection: close\r\n\r\n";
            await stream.WriteAsync(Encoding.ASCII.GetBytes(head), token);
            await stream.WriteAsync(body, token);
            await stream.FlushAsync(token);
        }
    }

    static async Task<string[]> ReadHead(Stream stream, CancellationToken token)
    {
        // Keep the binary body in the same buffered stream, even if it arrived with the headers.
        var bytes = new byte[8192];
        for (int n = 1; n <= bytes.Length; n++)
        {
            await stream.ReadExactlyAsync(bytes.AsMemory(n - 1, 1), token);
            if (n >= 4 && bytes.AsSpan(n - 4, 4).SequenceEqual("\r\n\r\n"u8))
                return Encoding.ASCII.GetString(bytes, 0, n - 4).Split("\r\n");
        }
        throw new InvalidDataException("Oversized HTTP request head");
    }
}
