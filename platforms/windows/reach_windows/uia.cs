using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using System.Windows.Automation;
using System.Web.Script.Serialization;

public static class ReachUIA {
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };
    static string Text(IDictionary<string,object> d, string key) { return d.ContainsKey(key) ? Convert.ToString(d[key]) : ""; }
    static Dictionary<string,object> Row(AutomationElement element, int depth) {
        var c=element.Current;
        var r=c.BoundingRectangle;
        var patterns=new List<string>();
        foreach(var p in element.GetSupportedPatterns()) patterns.Add(p.ProgrammaticName);
        var row=new Dictionary<string,object> {
            {"id",string.Join(".",element.GetRuntimeId())}, {"name",c.Name}, {"automation_id",c.AutomationId},
            {"control_type",c.ControlType.ProgrammaticName}, {"enabled",c.IsEnabled}, {"offscreen",c.IsOffscreen},
            {"depth",depth}, {"patterns",patterns}, {"password",c.IsPassword},
            {"bounds",new {x=r.IsEmpty ? 0 : r.X,y=r.IsEmpty ? 0 : r.Y,width=r.IsEmpty ? 0 : r.Width,height=r.IsEmpty ? 0 : r.Height}}
        };
        object value;
        if (!c.IsPassword && element.TryGetCurrentPattern(ValuePattern.Pattern,out value))
            row["value"]=((ValuePattern)value).Current.Value;
        return row;
    }
    [STAThread]
    public static int Main() {
        Console.InputEncoding=new UTF8Encoding(false);
        Console.OutputEncoding=new UTF8Encoding(false);
        try {
            var request=Json.Deserialize<Dictionary<string,object>>(Console.In.ReadToEnd());
            var root=AutomationElement.FromHandle(new IntPtr(Convert.ToInt64(request["hwnd"])));
            if(root==null) throw new Exception("Selected window is unavailable to UI Automation");
            var nodes=new List<Dictionary<string,object>>();
            var elements=new List<AutomationElement>();
            var queue=new Queue<Tuple<AutomationElement,int>>();
            queue.Enqueue(Tuple.Create(root,0));
            var clock=Stopwatch.StartNew();
            while(queue.Count>0 && nodes.Count<300 && clock.Elapsed.TotalSeconds<6) {
                var item=queue.Dequeue();
                try {
                    nodes.Add(Row(item.Item1,item.Item2)); elements.Add(item.Item1);
                    if(item.Item2<12) {
                        var child=TreeWalker.ControlViewWalker.GetFirstChild(item.Item1);
                        while(child!=null && queue.Count<350) {
                            queue.Enqueue(Tuple.Create(child,item.Item2+1));
                            child=TreeWalker.ControlViewWalker.GetNextSibling(child);
                        }
                    }
                } catch(ElementNotAvailableException) { }
            }
            string action=Text(request,"action");
            object result;
            if(action=="observe") result=new {available=true,nodes=nodes,truncated=queue.Count>0,route="windows.UIAutomation",observation_id=Guid.NewGuid().ToString()};
            else {
                var args=(Dictionary<string,object>)request["params"];
                if(!args.ContainsKey("selector")) throw new Exception("UIA actions need a selector from a current observation");
                var selector=(Dictionary<string,object>)args["selector"];
                if(Text(selector,"id")=="" && Text(selector,"name")=="" && Text(selector,"automation_id")=="")
                    throw new Exception("UIA selector needs runtime id, automation_id or name");
                int match=-1, count=0;
                for(int i=0;i<nodes.Count;i++) {
                    bool fits=true;
                    foreach(string key in new[]{"id","name","automation_id","control_type"})
                        if(Text(selector,key)!="" && Text(selector,key)!=Text(nodes[i],key)) fits=false;
                    if(fits) {match=i;count++;}
                }
                if(count!=1) throw new Exception("UIA selector matched "+count+" elements; select a unique current element");
                var element=elements[match];
                if(!element.Current.IsEnabled) throw new Exception("Selected accessibility element is disabled");
                switch(action) {
                    case "ui.invoke": ((InvokePattern)element.GetCurrentPattern(InvokePattern.Pattern)).Invoke(); break;
                    case "ui.set_value": ((ValuePattern)element.GetCurrentPattern(ValuePattern.Pattern)).SetValue(Text(args,"value")); break;
                    case "ui.select": ((SelectionItemPattern)element.GetCurrentPattern(SelectionItemPattern.Pattern)).Select(); break;
                    case "ui.toggle": ((TogglePattern)element.GetCurrentPattern(TogglePattern.Pattern)).Toggle(); break;
                    case "ui.expand": ((ExpandCollapsePattern)element.GetCurrentPattern(ExpandCollapsePattern.Pattern)).Expand(); break;
                    case "ui.collapse": ((ExpandCollapsePattern)element.GetCurrentPattern(ExpandCollapsePattern.Pattern)).Collapse(); break;
                    case "ui.focus": element.SetFocus(); break;
                    default: throw new Exception("Unsupported UIA action "+action);
                }
                result=new {status="delivered",effect_verified=false,action=action,element=nodes[match],route="windows.UIAutomation"};
            }
            Console.Write(Json.Serialize(new {ok=true,result=result})); return 0;
        } catch(Exception e) {
            Console.Write(Json.Serialize(new {ok=false,error=e.Message})); return 1;
        }
    }
}
