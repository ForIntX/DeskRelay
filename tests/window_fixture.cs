// Test-only desktop fixture. It closes itself without receiving a close command.
using System;
using System.Windows.Forms;
class WorkspaceFixture {
    [STAThread]
    static void Main() {
        using (var form = new Form())
        using (var timer = new Timer()) {
            form.Text = "DeskRelay workspace fixture";
            timer.Interval = 4000;
            timer.Tick += (sender, args) => form.Close();
            timer.Start();
            Application.Run(form);
        }
    }
}
