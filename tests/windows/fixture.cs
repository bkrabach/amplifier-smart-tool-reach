using System;
using System.IO;
using System.Text;
using System.Drawing;
using System.Windows.Forms;
using System.Web.Script.Serialization;

public static class ReachFixture {
    [STAThread]
    public static void Main(string[] args) {
        var work=Screen.PrimaryScreen.WorkingArea;
        var form=new Form {Text="Amplifier Reach native acceptance fixture",Width=Math.Min(650,work.Width-20),Height=Math.Min(310,work.Height-20),
            StartPosition=FormStartPosition.Manual,Location=new Point(work.X+10,work.Y+10)};
        var text=new TextBox {Name="ReachValue",AccessibleName="Amplifier Reach text",Font=new Font("Segoe UI",14)};
        text.SetBounds(30,30,520,35);form.Controls.Add(text);
        var button=new Button {Text="Increment",Name="ReachIncrement",AccessibleName="Amplifier Reach increment"};
        button.SetBounds(30,90,150,45);form.Controls.Add(button);
        var label=new Label {Text="Synthetic fixture only"};label.SetBounds(30,150,500,35);form.Controls.Add(label);
        int clicks=0,drags=0,scrolls=0;string lastKey="";bool lastControl=false;
        text.KeyDown+=(s,e)=>{lastKey=e.KeyCode.ToString();lastControl=e.Control;
            if(e.Control && e.KeyCode==Keys.A) {text.SelectAll();e.SuppressKeyPress=true;}};
        button.Click+=(s,e)=>{clicks++;label.Text="Clicks: "+clicks;};
        form.MouseUp+=(s,e)=>{drags++;};form.MouseWheel+=(s,e)=>{scrolls++;};
        var timer=new Timer {Interval=100};
        timer.Tick+=(s,e)=>{
            try {File.WriteAllText(args[0],new JavaScriptSerializer().Serialize(new {text=text.Text,clicks=clicks,drags=drags,scrolls=scrolls,last_key=lastKey,last_control=lastControl,selection_length=text.SelectionLength,hwnd=form.Handle.ToInt64()}),new UTF8Encoding(false));}
            catch(IOException) { }
        };
        timer.Start();Application.Run(form);timer.Dispose();form.Dispose();
    }
}
