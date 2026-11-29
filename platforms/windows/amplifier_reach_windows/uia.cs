using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using System.Runtime.InteropServices;
using System.Windows.Automation;
using System.Web.Script.Serialization;

public static class AmplifierReachUIA {
    // The legacy managed ValuePattern wrapper auto-focuses. A native UIA2
    // instance can explicitly disable that behavior. Slots below are from the
    // public Windows SDK UIAutomationClient.h COM interfaces (IUnknown based).
    [DllImport("ole32.dll")]
    static extern int CoCreateInstance(ref Guid clsid, IntPtr outer, uint context, ref Guid iid, out IntPtr value);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int SetBool(IntPtr self, int value);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int FromHandle(IntPtr self, IntPtr hwnd, out IntPtr value);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int Condition(IntPtr self, int property, [MarshalAs(UnmanagedType.Struct)] object value, out IntPtr condition);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int Find(IntPtr self, int scope, IntPtr condition, out IntPtr value);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int Pattern(IntPtr self, int pattern, out IntPtr value);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int SetString(IntPtr self, [MarshalAs(UnmanagedType.LPWStr)] string value);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int SimpleAction(IntPtr self);
    static T Method<T>(IntPtr instance, int slot) where T:class {
        return Marshal.GetDelegateForFunctionPointer(Marshal.ReadIntPtr(Marshal.ReadIntPtr(instance),slot*IntPtr.Size),typeof(T)) as T;
    }
    static void NativeAction(IntPtr hwnd, int[] runtimeId, string action, string text) {
        IntPtr automation=IntPtr.Zero, root=IntPtr.Zero, condition=IntPtr.Zero, element=IntPtr.Zero, pattern=IntPtr.Zero;
        try {
            var clsid=new Guid("e22ad333-b25f-460c-83d0-0581107395c9");
            var iid=new Guid("34723aff-0c9d-49d0-9896-7ab52df8cd8a");
            Marshal.ThrowExceptionForHR(CoCreateInstance(ref clsid,IntPtr.Zero,1,ref iid,out automation));
            Marshal.ThrowExceptionForHR(Method<SetBool>(automation,59)(automation,0));
            Marshal.ThrowExceptionForHR(Method<FromHandle>(automation,6)(automation,hwnd,out root));
            Marshal.ThrowExceptionForHR(Method<Condition>(automation,23)(automation,30000,runtimeId,out condition));
            Marshal.ThrowExceptionForHR(Method<Find>(root,5)(root,7,condition,out element));
            if(element==IntPtr.Zero) throw new Exception("Selected accessibility element changed before its value could be set");
            if(action=="ui.focus") Marshal.ThrowExceptionForHR(Method<SimpleAction>(element,3)(element));
            else {
                int kind=action=="ui.set_value" ? 10002 : action=="ui.invoke" ? 10000 : action=="ui.select" ? 10010 : action=="ui.toggle" ? 10015 : 10005;
                Marshal.ThrowExceptionForHR(Method<Pattern>(element,16)(element,kind,out pattern));
                if(pattern==IntPtr.Zero) throw new Exception("Selected control does not support "+action);
                if(action=="ui.set_value") Marshal.ThrowExceptionForHR(Method<SetString>(pattern,3)(pattern,text));
                else Marshal.ThrowExceptionForHR(Method<SimpleAction>(pattern,action=="ui.collapse" ? 4 : 3)(pattern));
            }
        } finally {
            foreach(var pointer in new[]{pattern,element,condition,root,automation}) if(pointer!=IntPtr.Zero) Marshal.Release(pointer);
        }
    }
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
                if(Array.IndexOf(new[]{"ui.invoke","ui.set_value","ui.select","ui.toggle","ui.expand","ui.collapse","ui.focus"},action)<0)
                    throw new Exception("Unsupported UIA action "+action);
                NativeAction(new IntPtr(Convert.ToInt64(request["hwnd"])),element.GetRuntimeId(),action,Text(args,"value"));
                result=new {status="delivered",effect_verified=false,action=action,element=nodes[match],route="windows.UIAutomation"};
            }
            Console.Write(Json.Serialize(new {ok=true,result=result})); return 0;
        } catch(Exception e) {
            Console.Write(Json.Serialize(new {ok=false,error=e.Message})); return 1;
        }
    }
}
