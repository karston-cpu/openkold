from manim import *

BG = "#0A0A0A"
PRIMARY = "#8C72F5"
SECONDARY = "#00F5FF"
ACCENT = "#39FF14"
TEXT_COLOR = "#EAEAEA"
MUTED = "#666666"
MONO = "Menlo"


class S1_Title(Scene):
    def construct(self):
        self.camera.background_color = BG

        title = Text("KoldEmail CRM", font_size=72, color=PRIMARY, weight=BOLD, font=MONO)
        self.play(Write(title), run_time=1.5)
        self.wait(0.5)

        tagline = Text("Self-hosted CRM", font_size=32, color=TEXT_COLOR, font=MONO)
        tagline.next_to(title, DOWN, buff=0.5)
        self.play(FadeIn(tagline), run_time=0.8)
        self.wait(1.0)

        self.play(FadeOut(Group(title, tagline)), run_time=0.5)


class S2_Features(Scene):
    def construct(self):
        self.camera.background_color = BG

        heading = Text("Everything you need", font_size=36, color=TEXT_COLOR, font=MONO)
        heading.to_edge(UP, buff=0.8)
        self.play(Write(heading), run_time=1.0)

        features = VGroup(
            self._feature("📇", "Contacts"),
            self._feature("📤", "SMS Campaigns"),
            self._feature("💬", "Conversations"),
            self._feature("🔗", "Form Webhooks"),
        )
        features.arrange_in_grid(2, 2, buff=0.8)
        features.move_to(ORIGIN + DOWN * 0.3)

        for f in features:
            self.play(FadeIn(f, scale=0.8), run_time=0.5)
            self.wait(0.3)

        self.wait(1.5)
        self.play(FadeOut(Group(heading, features)), run_time=0.5)

    def _feature(self, emoji, label):
        icon = Text(emoji, font_size=48)
        text = Text(label, font_size=22, color=TEXT_COLOR, font=MONO)
        text.next_to(icon, DOWN, buff=0.3)
        return VGroup(icon, text)


class S3_Clone(Scene):
    def construct(self):
        self.camera.background_color = BG

        heading = Text("Get the code", font_size=36, color=TEXT_COLOR, font=MONO)
        heading.to_edge(UP, buff=0.8)
        self.play(Write(heading), run_time=0.8)

        terminal = Rectangle(width=10, height=3, color=MUTED, stroke_width=1)
        terminal.set_fill("#111111", opacity=0.9)
        terminal.move_to(ORIGIN + DOWN * 0.3)

        prompt = Text("$ ", font_size=24, color=ACCENT, font=MONO)
        prompt.move_to(terminal.get_left() + RIGHT * 0.3)

        cmd = Text("git clone github.com/karston-cpu/koldemail", font_size=20, color=SECONDARY, font=MONO)
        cmd.next_to(prompt, RIGHT, buff=0.1)

        self.play(FadeIn(terminal), run_time=0.5)
        self.play(Write(prompt), run_time=0.3)
        self.play(Write(cmd), run_time=1.5)
        self.wait(1.5)

        self.play(FadeOut(Group(heading, terminal, prompt, cmd)), run_time=0.5)


class S4_Configure(Scene):
    def construct(self):
        self.camera.background_color = BG

        heading = Text("Add your Twilio keys", font_size=36, color=TEXT_COLOR, font=MONO)
        heading.to_edge(UP, buff=0.8)
        self.play(Write(heading), run_time=0.8)

        env_box = Rectangle(width=9, height=3.5, color=MUTED, stroke_width=1)
        env_box.set_fill("#111111", opacity=0.9)
        env_box.move_to(ORIGIN + DOWN * 0.3)

        lines = VGroup(
            Text("TWILIO_ACCOUNT_SID=AC...", font_size=18, color=SECONDARY, font=MONO),
            Text("TWILIO_AUTH_TOKEN=...", font_size=18, color=MUTED, font=MONO),
            Text("TWILIO_PHONE_NUMBER=+1...", font_size=18, color=MUTED, font=MONO),
        )
        lines.arrange(DOWN, aligned_edge=LEFT, buff=0.3)
        lines.move_to(env_box.get_center())

        self.play(FadeIn(env_box), run_time=0.5)
        for line in lines:
            self.play(Write(line), run_time=0.6)
            self.wait(0.2)

        self.wait(1.0)
        self.play(FadeOut(Group(heading, env_box, lines)), run_time=0.5)


class S5_Run(Scene):
    def construct(self):
        self.camera.background_color = BG

        heading = Text("Run it", font_size=36, color=TEXT_COLOR, font=MONO)
        heading.to_edge(UP, buff=0.8)
        self.play(Write(heading), run_time=0.8)

        terminal = Rectangle(width=10, height=3, color=MUTED, stroke_width=1)
        terminal.set_fill("#111111", opacity=0.9)
        terminal.move_to(ORIGIN + DOWN * 0.3)

        prompt = Text("$ ", font_size=24, color=ACCENT, font=MONO)
        prompt.move_to(terminal.get_left() + RIGHT * 0.3)

        cmd = Text("docker compose up -d", font_size=20, color=SECONDARY, font=MONO)
        cmd.next_to(prompt, RIGHT, buff=0.1)

        self.play(FadeIn(terminal), run_time=0.5)
        self.play(Write(prompt), run_time=0.3)
        self.play(Write(cmd), run_time=1.0)
        self.wait(0.5)

        checkmark = Text("✓", font_size=72, color=ACCENT, weight=BOLD)
        checkmark.move_to(terminal.get_center() + DOWN * 0.5)
        self.play(FadeIn(checkmark, scale=0.5), run_time=0.5)
        self.wait(1.5)

        self.play(FadeOut(Group(heading, terminal, prompt, cmd, checkmark)), run_time=0.5)


class S6_UseIt(Scene):
    def construct(self):
        self.camera.background_color = BG

        heading = Text("Start collecting leads", font_size=36, color=TEXT_COLOR, font=MONO)
        heading.to_edge(UP, buff=0.8)
        self.play(Write(heading), run_time=0.8)

        # Mini UI mockup
        ui = Rectangle(width=9, height=5, color=MUTED, stroke_width=1)
        ui.set_fill("#111118", opacity=0.9)
        ui.move_to(ORIGIN + DOWN * 0.3)

        # Sidebar
        sidebar = Rectangle(width=2.5, height=5, color=MUTED, stroke_width=0.5)
        sidebar.set_fill(PRIMARY, opacity=0.15)
        sidebar.move_to(ui.get_left() + RIGHT * 1.25)

        # Content area
        content = Rectangle(width=6, height=4, color=MUTED, stroke_width=0.5)
        content.set_fill("#0A0A12", opacity=0.8)
        content.move_to(ui.get_right() + LEFT * 3.2)

        # Fake contacts
        rows = VGroup()
        for i in range(4):
            row = Rectangle(width=5.5, height=0.6, color=MUTED, stroke_width=0.3)
            row.set_fill("#1A1A2E", opacity=0.6)
            rows.add(row)
        rows.arrange(DOWN, buff=0.15)
        rows.move_to(content.get_center())

        self.play(FadeIn(ui), run_time=0.5)
        self.play(FadeIn(sidebar), FadeIn(content), run_time=0.5)
        self.play(FadeIn(rows), run_time=0.5)
        self.wait(1.0)

        # Show "Send Campaign" button
        btn = Rectangle(width=2.5, height=0.7, color=PRIMARY, stroke_width=1)
        btn.set_fill(PRIMARY, opacity=0.8)
        btn.move_to(content.get_bottom() + UP * 0.5)
        btn_text = Text("Send Campaign", font_size=16, color=WHITE, font=MONO)
        btn_text.move_to(btn.get_center())

        self.play(FadeIn(Group(btn, btn_text)), run_time=0.5)
        self.wait(1.5)

        self.play(FadeOut(Group(heading, ui, sidebar, content, rows, btn, btn_text)), run_time=0.5)


class S7_Customize(Scene):
    def construct(self):
        self.camera.background_color = BG

        heading = Text("Make it yours", font_size=36, color=TEXT_COLOR, font=MONO)
        heading.to_edge(UP, buff=0.8)
        self.play(Write(heading), run_time=0.8)

        fork_icon = Text("⑂", font_size=72, color=PRIMARY)
        arrow = Arrow(LEFT, RIGHT, color=SECONDARY, stroke_width=3)
        ai_icon = Text("AI", font_size=72, color=SECONDARY, weight=BOLD, font=MONO)
        result = Text("Your CRM", font_size=36, color=ACCENT, font=MONO)

        fork_icon.move_to(LEFT * 3.5)
        arrow.move_to(ORIGIN)
        ai_icon.move_to(RIGHT * 3.5)
        result.next_to(ai_icon, DOWN, buff=0.8)

        self.play(FadeIn(fork_icon), run_time=0.8)
        self.wait(0.3)
        self.play(Create(arrow), run_time=0.5)
        self.play(FadeIn(ai_icon), run_time=0.8)
        self.wait(0.5)
        self.play(Write(result), run_time=0.8)
        self.wait(1.5)

        self.play(FadeOut(Group(heading, fork_icon, arrow, ai_icon, result)), run_time=0.5)


class S8_Outro(Scene):
    def construct(self):
        self.camera.background_color = BG

        url = Text("koldemail.com", font_size=48, color=PRIMARY, weight=BOLD, font=MONO)
        self.play(Write(url), run_time=1.5)
        self.wait(1.0)

        sub = Text("Free. Open source. Yours.", font_size=24, color=MUTED, font=MONO)
        sub.next_to(url, DOWN, buff=0.5)
        self.play(FadeIn(sub), run_time=0.8)
        self.wait(1.5)

        self.play(FadeOut(Group(url, sub)), run_time=0.5)
